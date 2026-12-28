"""One writable rule for the whole pipeline (roadmap «TibiLeads fixes found
while sending» 15-16, owner 2026-12-28).

Between 12-22 and 12-28 the heartbeat chose «Decision: write_campaign (1 new
prospect(s) with no drafts ready)» every cycle: decide_next_action counted a
verified 'new' prospect as writable, but the Writer dropped it (a generic
address with a named colleague waiting), so nothing was ever written and the
Scout never ran — 89 discovered companies sat unchecked for people.

Now the Writer's own filter is the single shared rule (state.not_writable_reason):
the decision counts with it, and a prospect the rule rejects is parked as
'not_writable' with its readable reason after two heartbeats. And a verified
'queued' person in an active campaign with no email at all goes back to 'new'
on their own, where the Writer reads.
"""

from types import SimpleNamespace

import pytest
import pytest_asyncio

from sellbird.agents.writer import Writer
from sellbird.main import decide_next_action
from sellbird.models.campaign import Campaign, EmailStep
from sellbird.models.prospect import Prospect
from sellbird.state import (
    NOT_WRITABLE_REASON_KEY,
    NOT_WRITABLE_SKIPS_KEY,
    StateManager,
)
from tests.test_writer_retry import GOOD, FakeBrain, CONFIG  # noqa: F401


@pytest_asyncio.fixture
async def state(tmp_path):
    state = StateManager(str(tmp_path / "w.db"))
    await state.init_db()
    return state


async def status(state, pid):
    return (await state.get_prospect(pid)).status


async def action(state):
    return await decide_next_action(None, state, CONFIG,
                                    summary=await state.get_state_summary())


async def add_role_address(state):
    """info@ of a company that has a named, deliverable colleague: the Writer
    writes to the person, never to the inbox — so the inbox is unwritable."""
    info = await state.add_prospect(Prospect(
        first_name="", last_name="", title="", company="Acme",
        industry="Roofing", email="info@acme.test", email_status="verified",
    ))
    await state.add_prospect(Prospect(
        first_name="Ana", last_name="Lopez", title="Owner", company="Acme",
        industry="Roofing", email="ana@acme.test", email_status="verified",
        status="contacted",
    ))
    return info


async def add_named(state, n=1):
    return await state.add_prospect(Prospect(
        first_name=f"P{n}", last_name="Doe", title="Owner", company=f"Co{n}",
        industry="Roofing", email=f"p{n}@co{n}.test", email_status="verified",
    ))


async def add_active_campaign(state, pid):
    campaign = Campaign(
        id="", name="camp", channel="email",
        sequence=[EmailStep(step=1, subject="s", body="b", delay_days=0)],
        prospect_ids=[pid], status="active",
    )
    return await state.add_campaign(campaign)


@pytest.mark.asyncio
async def test_an_unwritable_new_prospect_never_chooses_write_campaign(state):
    await add_role_address(state)
    assert await action(state) == "prospect"
    # The Writer agrees: it writes nothing and spends no model call.
    brain = FakeBrain(reply=GOOD)
    await Writer(brain, state, CONFIG, None).run()
    assert brain.calls == 0


@pytest.mark.asyncio
async def test_two_heartbeats_park_the_prospect_with_its_reason(state):
    pid = await add_role_address(state)
    for _ in range(2):
        assert await status(state, pid) == "new"
        await state.get_state_summary()
    assert await status(state, pid) == "not_writable"
    reason = await state.get_setting(NOT_WRITABLE_REASON_KEY + pid)
    assert reason == "es una dirección genérica y hay una persona con nombre"
    # parked: no longer counted, the heartbeat moves on for good
    assert await state.get_setting(NOT_WRITABLE_SKIPS_KEY + pid) in (None, "")
    assert await action(state) == "prospect"


@pytest.mark.asyncio
async def test_queued_verified_with_no_email_in_an_active_campaign_returns_to_new_and_gets_written(state):
    pid = await add_named(state)
    await state.update_prospect_status(pid, "queued")
    await add_active_campaign(state, pid)
    # A stale not-writable mark from an earlier life is cleared on the way.
    await state.set_setting(NOT_WRITABLE_SKIPS_KEY + pid, "1")

    await state.get_state_summary()  # the requeue rides on the summary
    assert await status(state, pid) == "new"
    brain = FakeBrain(reply=GOOD)
    await Writer(brain, state, CONFIG, None).run()
    assert brain.calls > 0
    assert await status(state, pid) == "queued"


@pytest.mark.asyncio
async def test_queued_with_a_pending_draft_stays_queued(state):
    pid = await add_named(state)
    await state.update_prospect_status(pid, "queued")
    campaign_id = await add_active_campaign(state, pid)
    await state.add_outbox_item(
        prospect_id=pid, to_email="p1@co1.test", subject="s", body="b",
        send_at="2099-01-01T09:00:00", status="pending_review",
        campaign_id=campaign_id, step=1,
    )
    await state.get_state_summary()
    assert await status(state, pid) == "queued"


@pytest.mark.asyncio
async def test_a_writable_new_prospect_still_chooses_write_campaign(state):
    await add_named(state)
    assert await action(state) == "write_campaign"
    brain = FakeBrain(reply=GOOD)
    await Writer(brain, state, CONFIG, None).run()
    assert brain.calls > 0


@pytest.mark.asyncio
async def test_company_that_replied_is_unwritable_and_parked_with_reason(state):
    from sellbird.state import COMPANY_STOP_KEY
    pid = await add_named(state)
    who = await state.add_prospect(Prospect(
        first_name="Bo", last_name="Kim", title="CTO", company="Co1",
        industry="Roofing", email="bo@co1.test", email_status="verified",
        status="replied",
    ))
    await state.set_setting(COMPANY_STOP_KEY + who, "Bo Kim")
    assert await action(state) == "prospect"
    for _ in range(2):
        await state.get_state_summary()
    assert await status(state, pid) == "not_writable"
    assert await state.get_setting(NOT_WRITABLE_REASON_KEY + pid) == \
        "alguien de su empresa ya respondió"
