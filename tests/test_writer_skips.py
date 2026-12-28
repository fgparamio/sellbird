"""Every person the Writer doesn't write for has a visible reason.

Seven verified people got no first email and nothing said why: someone at
their company had replied, and the Writer dropped them in silence.
"""

import logging
import sqlite3

import pytest

from sellbird.agents.writer import Writer
from sellbird.models.prospect import Prospect
from tests.test_writer_retry import CONFIG, GOOD, FakeBrain, state  # noqa: F401  (state is a fixture)


async def add(state, email, **kw):
    fields = {"first_name": "Ana", "last_name": "Doe", "title": "Owner", "company": "Acme",
              "industry": "Roofing", "email_status": "verified"} | kw
    return await state.add_prospect(Prospect(email=email, **fields))


async def reason(state, pid):
    return (await state.person_record(pid))["why_no_email"]


@pytest.mark.asyncio
async def test_a_colleague_reply_is_shown_on_the_person_and_logged(state, caplog):
    answered = await add(state, "bo@acme.example", first_name="Bo")
    await state.update_prospect_status(answered, "replied")
    await state.stop_company(answered)
    pid = await add(state, "ana@acme.example")
    caplog.set_level(logging.INFO, logger="sellbird.writer")

    writer = Writer(FakeBrain(reply=GOOD), state, CONFIG, None)
    await writer.run()
    await writer.run()

    assert "Bo Doe at the same company already replied" in await reason(state, pid)
    assert "already replied" in caplog.text
    with sqlite3.connect(state.db_path) as db:
        logged = db.execute("SELECT details_json FROM actions WHERE action_type = 'write_skip'").fetchall()
    assert len(logged) == 1  # once, not every cycle
    assert "example" not in str(logged[0])  # no addresses in the log


@pytest.mark.asyncio
async def test_an_undeliverable_address_has_a_reason(state):
    pid = await add(state, "ana@acme.example", email_status="guess")
    await Writer(FakeBrain(reply=GOOD), state, CONFIG, None).run()
    assert "no deliverable email address" in await reason(state, pid)


@pytest.mark.asyncio
async def test_a_role_address_waiting_for_a_named_person_has_a_reason(state):
    inbox = await add(state, "info@acme.example", first_name="", last_name="", title="")
    await add(state, "ana@acme.example")
    await Writer(FakeBrain(reply=GOOD), state, CONFIG, None).run()
    assert "named person" in await reason(state, inbox)


@pytest.mark.asyncio
async def test_a_queued_person_with_no_email_still_says_why(state):
    answered = await add(state, "bo@acme.example", first_name="Bo")
    await state.update_prospect_status(answered, "replied")
    await state.stop_company(answered)
    pid = await add(state, "ana@acme.example")
    await state.queue_prospect_if_unsent(pid)
    assert "already replied" in await reason(state, pid)


@pytest.mark.asyncio
async def test_a_failed_draft_is_noted_and_cleared_once_written(state):
    pid = await add(state, "ana@acme.example")
    brain = FakeBrain(reply="not a sequence")
    writer = Writer(brain, state, CONFIG, None)
    await writer.run()
    assert "attempt 1 of 3" in await reason(state, pid)
    brain.reply = GOOD
    await writer.run()
    assert await reason(state, pid) == ""
