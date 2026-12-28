"""Approving a campaign's follow-ups apart from its first emails, showing its
risky people who got no email, and headlines that carry the real total."""
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from sellbird import mcp_cards
from sellbird.state import HELD_FOR_REVIEW
from tests.test_campaign_approve import _campaign, _item, _status, client, run  # noqa: F401
from tests.test_i18n_es import _tr
from tests.test_outbox_native import seed_prospect
from tests.test_risky_section import _active

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "sellbird" / "web" / "app.js"


def _row(http, cid):
    return next(x for x in http.get("/api/campaigns").json() if x["id"] == cid)


# ── follow-ups ──


def test_follow_ups_are_approved_on_their_own(client):  # noqa: F811
    s, http = client

    async def setup():
        a, b = await _campaign(s, "a"), await _campaign(s, "b")
        return a, {
            "first": await _item(s, a, "p1"),
            "step2": await _item(s, a, "p2", step=2),
            "step3": await _item(s, a, "p3", step=3),
            "held": await _item(s, a, "p4", step=2, error=HELD_FOR_REVIEW + " link"),
            "reply": await _item(s, a, "p5", step=2, kind="reply"),
            "other": await _item(s, b, "p6", step=2),
        }
    a, ids = run(setup())
    assert _row(http, a)["approvable_follow_ups"] == 2
    assert _row(http, a)["approvable_first"] == 1
    assert http.post(f"/api/campaigns/{a}/approve-follow-ups").json() == {"success": True, "approved": 2}
    assert _status(s, ids["step2"])[:2] == ("approved", "you")
    assert _status(s, ids["step3"])[:2] == ("approved", "you")
    for k in ("first", "held", "reply", "other"):
        assert _status(s, ids[k])[0] == "pending_review", k
    assert _row(http, a)["approvable_follow_ups"] == 0


def test_approving_follow_ups_with_none_waiting_never_approves_first_emails(client):  # noqa: F811
    s, http = client

    async def setup():
        a = await _campaign(s)
        return a, await _item(s, a, "p1")
    a, first = run(setup())
    assert http.post(f"/api/campaigns/{a}/approve-follow-ups").json() == {"success": True, "approved": 0}
    assert _status(s, first)[0] == "pending_review"
    assert http.post("/api/campaigns/nope/approve-follow-ups").status_code == 404


def test_a_campaign_with_no_follow_ups_offers_none(client):  # noqa: F811
    s, http = client

    async def setup():
        a = await _campaign(s)
        await s.set_campaign_no_follow_ups(a, True)
        return a, await _item(s, a, "p1", step=2)   # one that slipped in later
    a, late = run(setup())
    assert _row(http, a)["approvable_follow_ups"] == 0
    assert http.post(f"/api/campaigns/{a}/approve-follow-ups").json()["approved"] == 0
    assert _status(s, late)[0] == "pending_review"


# ── risky people with no email ──


def test_a_campaign_says_who_got_no_email_because_the_address_is_risky(client):  # noqa: F811
    s, http = client

    async def setup():
        risky = await seed_prospect(s, email="ana@acme.example", estatus="risky")
        written = await seed_prospect(s, email="cy@acme.example", estatus="risky")
        sure = await seed_prospect(s, email="bob@acme.example", estatus="verified")
        cid = await _active(s, [risky, written, sure])
        await _item(s, cid, written)
        return cid, risky
    cid, risky = run(setup())
    assert _row(http, cid)["no_email_risky"] == [risky]
    assert http.get("/api/outbox").json()["risky_total"] == 1   # the same people the link opens


# ── the headline carries the real total ──


def _many(s, n):
    async def go():
        for i in range(n):
            await _item(s, "c", f"p{i}")
    run(go())


def test_today_counts_every_email_waiting_not_just_the_first_200(client):  # noqa: F811
    s, http = client
    _many(s, 201)
    got = http.get("/api/today").json()
    assert got["stats"]["outbox_pending"] == 201
    [card] = [i for i in got["items"] if i["key"] == "outbox"]
    assert card["title"] == "201 emails waiting for approval"


def test_the_waiting_card_counts_every_email_not_the_listed_ones():
    listed = [{"kind": "sequence", "subject": "s", "context": {}} for _ in range(100)]
    needs = mcp_cards.needs_you_card(
        {"pending": listed, "pending_total": 379}, [], {"leads": []}, {"waiting": []}, {"pending": []})
    assert needs["count"] == 379
    assert needs["stats"][0] == [379, "emails"]
    assert needs["answer"].startswith("379 things are waiting")


def test_the_cli_outbox_headline_is_the_real_total(client, monkeypatch, capsys):  # noqa: F811
    s, _ = client
    _many(s, 60)
    import sellbird.state
    from sellbird.cli import cmd_outbox
    monkeypatch.setattr(sellbird.state, "StateManager", lambda *a, **k: s)
    cmd_outbox(SimpleNamespace(approve="", approve_all=False, reject="", approve_campaign=""))
    assert "60 awaiting approval" in capsys.readouterr().out


# ── the dashboard ──


def _js(names, expr):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    source = APP.read_text(encoding="utf-8")
    parts = []
    for name in names:
        match = re.search(rf"^function {name}\(.*?^}}\n", source, re.S | re.M)
        assert match, name
        parts.append(match.group(0))
    script = "\n".join(parts) + f"\nprocess.stdout.write(String({expr}));"
    return subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8",
                          check=True, timeout=30).stdout


def test_the_campaign_has_one_button_for_first_emails_and_another_for_follow_ups():
    html = _js(["campaignApproveBtn"], "campaignApproveBtn({approvable_first: 0, approvable_follow_ups: 76}, 0)")
    assert "approveFollowUps(0)" in html and "Approve follow-ups (76)" in html and "approveCampaign(" not in html
    html = _js(["campaignApproveBtn"], "campaignApproveBtn({approvable_first: 3, approvable_follow_ups: 2}, 1)")
    assert "Approve campaign (3)" in html and "Approve follow-ups (2)" in html


def test_the_campaign_says_how_many_got_no_email_and_links_to_risky():
    html = _js(["escHtml", "campaignNoEmailLine"], "campaignNoEmailLine({no_email_risky: ['a', 'b']})")
    assert "2 with no email: doubtful address" in html and "ob-risky" in html
    assert _js(["escHtml", "campaignNoEmailLine"], "campaignNoEmailLine({no_email_risky: []})") == ""


def test_those_people_are_not_shown_as_waiting():
    c = ("{no_email_risky: ['a'], recipients: [{id: 'a', status: 'queued'}, "
         "{id: 'b', status: 'queued'}]}")
    html = _js(["campaignProgress"], f"campaignProgress({c})")
    assert "Waiting: 1" in html and "No email: 1" in html and "Closed out" not in html


def test_the_new_texts_read_in_spanish():
    en = ["Approve follow-ups (76)", "63 with no email: doubtful address",
          "1 with no email: doubtful address", "Approved 1 follow-up", "Approved 76 follow-ups",
          "Approve 76 follow-ups of «Example»? They will really be sent, on schedule. "
          "First emails, replies and emails held for review are left out.",
          "no email: doubtful address", "No email", "See them in Outbox → Risky"]
    got = _tr("es", en)
    assert got["Approve follow-ups (76)"] == "Aprobar seguimientos (76)"
    assert got["63 with no email: doubtful address"] == "63 sin correo: dirección dudosa"
    assert [e for e, es in got.items() if e == es] == []
