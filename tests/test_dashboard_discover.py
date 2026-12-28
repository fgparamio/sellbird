"""Find businesses in the dashboard: company count, empty cities, resume, placeholders."""

import json
import re
from pathlib import Path

import pytest

from sellbird.collectors import discover as D
from tests.test_dashboard_live_status import _sql, _ts, client, env  # noqa: F401

WEB = Path(__file__).resolve().parents[1] / "sellbird" / "web"


def _estimate(client, **body):
    r = client.post("/api/discover/estimate", json={"provider": "claude_search", **body})
    assert r.status_code == 200, r.text
    return r.json()


def test_empty_cities_mean_the_icp_s_places(client):
    from sellbird.config import load_config
    places = list(load_config().icp.geography) or [""]
    data = _estimate(client, cities=[])
    assert data["queries"] == [q.keyword() for q in D.build_queries(load_config(), cities=places)]


def test_the_estimate_derives_results_per_query_from_the_companies_wanted(client):
    data = _estimate(client, companies=80)
    n = data["query_count"]
    assert data["companies"] == 80 and data["quota"] is True
    assert data["per_query"] == min(20, -(-120 // n))
    assert data["reachable"] == min(80, data["per_query"] * n)


def _stuck(env, params):
    _sql(env, "INSERT INTO runs (id, stage, provider, status, params_json, started_at) "
              "VALUES ('r', 'discover', 'claude_search', 'running', ?, ?)",
         (json.dumps(params), _ts(60 * 24 * 6)))


PLAN = {"done": 1, "queries": 3, "target": 10, "new": 4,
        "plan": [{"term": t, "location": "Town", "depth": 30, "limit": 5, "coordinate": "",
                  "preset": ""} for t in ("a", "b", "c")]}


def test_a_stopped_search_says_why_and_offers_to_resume(client, env):
    _stuck(env, PLAN)
    left = client.get("/api/discover/providers").json()["unfinished"]
    assert (left["done"], left["total"], left["resumable"]) == (1, 3, True)
    status = client.get("/api/live-status").json()
    assert "closed, restarted" in status["next"] and "1 of 3" in status["next"]
    assert status["next_tab"] == "discover"


def test_resume_runs_only_what_is_left(client, env, monkeypatch):
    _stuck(env, PLAN)
    seen = {}

    async def run_prospecting(state, config, provider, queries, **kw):
        from sellbird.pipeline import PipelineReport
        seen.update(kw, provider=provider, terms=[q.term for q in queries])
        return PipelineReport(discover={})
    monkeypatch.setattr("sellbird.pipeline.run_prospecting", run_prospecting)
    r = client.post("/api/discover/resume", json={"max_spend": 2})
    assert r.status_code == 200 and r.json()["queries"] == 2
    client.get("/api/discover/providers")
    assert seen["terms"] == ["b", "c"] and seen["resume_of"] == "r"
    assert seen["target"] == 6 and seen["provider"] == "claude_search"


def test_resume_with_nothing_to_resume(client):
    assert client.post("/api/discover/resume", json={}).status_code == 409


def test_a_newer_run_silences_an_old_stuck_one(client, env):
    _stuck(env, {})
    _sql(env, "INSERT INTO runs (id, stage, status, started_at) VALUES "
              "('n', 'discover', 'completed', ?)", (_ts(5),))
    assert client.get("/api/live-status").json()["stopped"] == []


def _tag(html, ident):
    return re.search(rf'<input[^>]*id="{ident}"[^>]*>', html).group(0)


def test_placeholders_do_not_look_like_values():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'placeholder="Leave empty to use your ICP\'s places"' in _tag(html, "disc-cities")
    assert "Cities (optional)" in html
    assert 'placeholder="Choose or type a language"' in _tag(html, "fd-language")
    assert 'placeholder="Choose or type a country"' in _tag(html, "fd-country")
    css = (WEB / "app.css").read_text(encoding="utf-8")
    assert re.search(r"\.form-input::placeholder\s*\{[^}]*font-style:\s*italic", css)


def test_the_form_asks_how_many_companies():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert "How many companies do you want?" in html and 'id="disc-limit"' not in html


def test_the_new_texts_have_spanish():
    from tests.test_i18n_es import _tr
    texts = ["How many companies do you want?", "Cities (optional)", "Leave empty to use your ICP's places",
             "Choose or type a language", "Choose or type a country", "Resume search",
             "3 queries · uses your Claude plan, about $0.24", "Run, uses your Claude plan",
             "A search stopped before finishing"]
    got = _tr("es", texts)
    assert not [en for en, es in got.items() if es == en], got
    assert got["How many companies do you want?"] == "¿Cuántas empresas quieres?"
