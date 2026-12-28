"""Bounces that used to go unrecorded (owner 2026-12-28: six of eight emails to
risky addresses were rejected and suppressions learned nothing). Microsoft 365
writes them from MicrosoftExchange…@, in the mailbox's language, often without
In-Reply-To, and they can land in Junk."""
import json

import pytest

from sellbird.agents.handler import BOUNCE_COUNT_KEY
from sellbird.integrations.mail_provider import InboundMessage, looks_like_bounce
from tests.test_microsoft import Graph, graph, provider  # noqa: F401  (graph is a fixture)
from tests.test_outbox_native import (  # noqa: F401  (state is a fixture)
    FakeProvider, _now_iso, seed_prospect, state,
)
from tests.test_suppressions import make_handler

EXCHANGE = "microsoftexchange329e71ec88ae4615bbc36ab6ce41109e@tenant.onmicrosoft.example"
DSN = {"content-type": 'multipart/report; report-type=delivery-status; boundary="x"'}


@pytest.mark.parametrize("sender,subject,headers,expected", [
    (EXCHANGE, "No se puede entregar: hola", None, True),
    ("someone@acme.example", "No se puede entregar: hola", None, True),
    ("someone@acme.example", "No se pudo entregar: hola", None, True),
    ("system@acme.example", "Informe", DSN, True),
    # A delay is not a bounce: the message may still arrive.
    ("postmaster@acme.example", "Delivery Status Notification (Delay)", DSN, False),
    (EXCHANGE, "Entrega retrasada: hola", DSN, False),
    ("ana@acme.example", "Re: hola", None, False),
    ("ana@acme.example", "Re: el paquete no se puede entregar", None, False),
])
def test_what_counts_as_a_bounce(sender, subject, headers, expected):
    assert looks_like_bounce(sender, subject, headers) is expected


async def _sent(state, email, estatus="risky"):
    pid = await seed_prospect(state, email=email, status="contacted", estatus=estatus)
    item = await state.add_outbox_item(prospect_id=pid, to_email=email, subject="s", body="b",
                                       send_at=_now_iso(), status="approved", campaign_id="c1", step=1)
    await state.update_outbox_item(item, status="sent", message_id=f"<{pid}@x>", sent_at=_now_iso())
    return pid


def _ndr(email, provider_id="n1"):
    """As Exchange sends it: no In-Reply-To, the recipient only in the text."""
    return InboundMessage(provider_id=provider_id, from_email=EXCHANGE,
                          subject="No se puede entregar: s", is_bounce=True,
                          body=f"Su mensaje a {email.upper()} no se pudo entregar.")


async def _read(state, *messages):
    mailbox = FakeProvider()
    mailbox.inbound = list(messages)
    await make_handler(state, mailbox)._run_native()


@pytest.mark.asyncio
async def test_a_bounce_without_in_reply_to_is_matched_by_recipient_and_counted(state):
    pid = await _sent(state, "ana@acme.example")
    await _read(state, _ndr("ana@acme.example"))
    assert await state.is_suppressed("ana@acme.example") == "bounced"
    assert (await state.get_prospect(pid)).email_status == "invalid"
    assert await state.get_setting(BOUNCE_COUNT_KEY) == "1"


@pytest.mark.asyncio
async def test_a_bounce_dropped_before_this_fix_is_recorded_once(state):
    await _sent(state, "ana@acme.example")
    await state.mark_reply_processed("n1")     # read as an unknown sender and dropped
    await _read(state, _ndr("ana@acme.example"))
    await _read(state, _ndr("ana@acme.example"))
    assert await state.is_suppressed("ana@acme.example") == "bounced"
    assert await state.get_setting(BOUNCE_COUNT_KEY) == "1"


@pytest.mark.asyncio
async def test_bounces_already_counted_are_not_counted_again(state):
    await _sent(state, "ana@acme.example")
    await state.add_suppression("address", "ana@acme.example", "bounced")
    await state.mark_reply_processed("n1")
    await state.mark_reply_processed("n2")
    await _read(state, _ndr("ana@acme.example"), _ndr("nobody@else.example", "n2"))
    assert await state.get_setting(BOUNCE_COUNT_KEY, "0") == "0"


@pytest.mark.asyncio
async def test_risky_bounces_are_counted_for_the_risky_section(state):
    await _sent(state, "ana@acme.example")
    await _sent(state, "bob@acme.example")
    await _sent(state, "cy@acme.example", estatus="verified")
    await _read(state, _ndr("ana@acme.example"), _ndr("cy@acme.example", "n2"))
    assert await state.risky_bounce_stats() == {"sent": 2, "bounced": 1}


def _graph_item(i, sender, subject, **extra):
    return {"id": i, "subject": subject, "body": {"content": "x"},
            "from": {"emailAddress": {"address": sender}}, **extra}


@pytest.mark.asyncio
async def test_bounces_in_junk_are_read_but_other_junk_is_not(graph):
    graph.junk = [_graph_item("j1", EXCHANGE, "No se puede entregar: s"),
                  _graph_item("j2", "spam@ads.example", "Buy now")]
    assert [(m.provider_id, m.is_bounce) for m in await provider(graph).get_replies()] == [("j1", True)]


@pytest.mark.asyncio
async def test_a_report_with_only_a_sender_field_is_not_skipped(graph):
    item = _graph_item("m1", "", "Undeliverable: s")
    del item["from"]
    item["sender"] = {"emailAddress": {"address": "postmaster@acme.example"}}
    graph.inbox = [item]
    assert [m.from_email for m in await provider(graph).get_replies()] == ["postmaster@acme.example"]
