"""Discovery runs: how many companies, what stops them, and picking them up again."""

import sqlite3

import pytest

from sellbird.collectors import discover as D
from tests.test_discover import FakeProvider, biz, config, offline, register, state  # noqa: F401


def _queries(n):
    return [D.DiscoveryQuery(term="roofer", location=f"Town {i}") for i in range(n)]


def _batches(n, per=1):
    return [[biz(name=f"Co {i}-{j}", domain=f"co{i}x{j}.example.com") for j in range(per)]
            for i in range(n)]


class QuotaProvider(FakeProvider):
    """Spends a subscription's quota, not money (like Claude web search)."""
    quota_only = True

    def estimate(self, queries):
        return 0.08 * len(queries)


@pytest.mark.asyncio
async def test_a_quota_source_runs_past_the_cap_and_says_what_each_phrase_cost(state, config, register):
    fake = register(QuotaProvider(_batches(5), per_query_cost=1.0))
    report = await D.run_discovery(state, config, "fake", _queries(5), max_spend=0.1)
    assert fake.calls == 5 and report.stopped == ""
    assert report.queries_ran == 5 and report.new_companies == 5
    assert [round(q["cost"], 2) for q in report.per_query] == [1.0] * 5
    assert report.per_query[0] == {"query": "roofer Town 0", "cost": 1.0, "found": 1}
    assert len(report.warnings) == 1 and "no money" in report.warnings[0]
    assert report.as_dict()["per_query"] and report.as_dict()["warnings"]


def test_only_claude_search_is_a_quota_source():
    assert [k for k, p in D.PROVIDERS.items() if p.quota_only] == ["claude_search"]


def test_a_company_count_is_spread_over_the_queries():
    out = D.spread(_queries(10), 80)
    assert [q.limit for q in out] == [12] * 10          # with headroom for junk and repeats
    assert D.spread(_queries(2), 80, max_per=20)[0].limit == 20
    assert D.spread(_queries(100), 5)[0].limit == 1


@pytest.mark.asyncio
async def test_a_run_stops_once_it_has_the_companies_asked_for(state, config, register):
    fake = register(FakeProvider(_batches(10, per=3)))
    report = await D.run_discovery(state, config, "fake", _queries(10), target=6)
    assert fake.calls == 2 and report.new_companies == 6
    assert report.stopped == "target reached"
    assert (await state.get_runs())[0]["status"] == "completed"
    assert await D.unfinished_run(state) is None


class Exhausted(FakeProvider):
    fail_at = 3

    async def fetch(self, client, env, query):
        if self.calls + 1 == self.fail_at:
            self.calls += 1
            raise D.ProviderExhausted("Claude: usage limit reached")
        return await super().fetch(client, env, query)


@pytest.mark.asyncio
async def test_a_stopped_run_says_why_and_resumes_where_it_was(state, config, register):
    register(Exhausted(_batches(5)))
    await D.run_discovery(state, config, "fake", _queries(5))
    left = await D.unfinished_run(state)
    assert left["why"] == "Claude: usage limit reached"
    assert (left["done"], left["total"], left["resumable"]) == (2, 5, True)

    fake = register(FakeProvider(_batches(5)[2:]))
    queries = D.remaining_queries(left)
    assert [q.location for q in queries] == ["Town 2", "Town 3", "Town 4"]
    report = await D.run_discovery(state, config, "fake", queries, resume_of=left["run_id"])
    assert fake.calls == 3 and report.new_companies == 3
    assert await D.unfinished_run(state) is None


def _age_runs(state, when="2020-01-01 00:00:00", status="running", params="{}"):
    with sqlite3.connect(state.db_path) as db:
        db.execute("INSERT INTO runs (id, stage, provider, status, params_json, started_at) "
                   "VALUES ('old', 'discover', 'fake', ?, ?, ?)", (status, params, when))


@pytest.mark.asyncio
async def test_an_old_row_stuck_in_running_is_closed_and_blocks_nothing(state, config, register):
    _age_runs(state)
    left = await D.unfinished_run(state)
    assert left["resumable"] is False and "closed, restarted" in left["why"]

    fake = register(FakeProvider(_batches(1)))
    report = await D.run_discovery(state, config, "fake", _queries(1))
    assert fake.calls == 1 and report.stopped == ""
    old = next(r for r in await state.get_runs() if r["id"] == "old")
    assert old["status"] == "interrupted" and old["error"]
    assert await D.unfinished_run(state) is None        # a newer run supersedes it


class Killed(FakeProvider):
    async def fetch(self, client, env, query):
        if self.calls == 1:
            raise KeyboardInterrupt
        return await super().fetch(client, env, query)


@pytest.mark.asyncio
async def test_an_interrupted_run_keeps_its_place(state, config, register):
    register(Killed(_batches(3)))
    with pytest.raises(KeyboardInterrupt):
        await D.run_discovery(state, config, "fake", _queries(3))
    left = await D.unfinished_run(state)
    assert (left["done"], left["total"], left["resumable"]) == (1, 3, True)
    assert "interrupted" in left["why"]
