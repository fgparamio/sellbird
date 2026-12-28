"""Find new prospects for one campaign, with agents that check each other.

A planner turns the campaign's own first email, the wanted country, language
and a free description into an audience and a few web searches. The Scout
searches and reads each company's site. Two judges then look at every
company on their own, without seeing each other's verdict: one asks "would
this company buy what the campaign offers?", the other "is it in that
country and does it serve customers in that language?". Only a company both
accept goes on, and the planner's next round reads what they rejected and why,
so the searches get closer to the audience round after round.

From an accepted company one person is taken: the first whose address the
Scout verified, who is not already a prospect and not on the never-email
list. They join the campaign as ``queued`` and the campaign goes back to
``draft``, so the sender stages their first email into the Outbox, where it
waits for approval like any other. Nothing here sends or approves.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Callable

from bs4 import BeautifulSoup

from sellbird.untrusted import UNTRUSTED_RULE, fence

logger = logging.getLogger(__name__)

MAX_COUNT = 50
ROUNDS = 4
# The Scout's own politeness budget per cycle; a round is one cycle.
QUERIES_PER_ROUND = 3
JUDGE_BATCH = 8
SOURCE = "prospect_hunt"


def places(text: str) -> str:
    """The country field as typed, which may list several: "España, México"
    reads as "any one of: España, México", so no company has to be in all."""
    names = [p.strip() for p in re.split(r"[,;\n]+", text or "") if p.strip()]
    if len(names) > 1:
        return "any one of: " + ", ".join(names)
    name = names[0] if names else ""
    if re.search(r" (?:y|e|and|or|o) ", name):   # "España y Latinoamérica"
        return f"any part of: {name}"
    return name


def page_text(html: str) -> str:
    """The first words a visitor reads, for a site with no description: a judge
    given only a name rejects the company."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    return " ".join(soup.get_text(" ").split())[:500]


@dataclass
class HuntReport:
    wanted: int
    found: int = 0
    prospect_ids: list = field(default_factory=list)
    checked: int = 0
    rejected: list = field(default_factory=list)      # {domain, by, why}
    skipped: list = field(default_factory=list)       # {domain, why}: never judged
    queries: list = field(default_factory=list)
    audience: str = ""
    rounds: int = 0
    stopped: str = ""                                 # done | exhausted | brain | failed

    def as_dict(self) -> dict:
        return asdict(self)


class ProspectHunt:
    def __init__(self, brain, state, scout, *, rounds: int = ROUNDS):
        self.brain, self.state, self.scout, self.rounds = brain, state, scout, rounds

    async def run(self, campaign_id: str, *, count: int, language: str, country: str,
                  description: str, progress: Callable[[dict], None] | None = None) -> HuntReport:
        campaign = await self._campaign(campaign_id)
        report = HuntReport(wanted=count)
        if campaign is None:
            report.stopped = "failed"
            return report
        ask = {"language": language, "country": places(country), "description": description}
        seen: set[str] = set()

        def tell(phase: str):
            if progress:
                progress({"phase": phase, "found": report.found, "wanted": count,
                          "checked": report.checked, "round": report.rounds})

        while report.found < count and report.rounds < self.rounds:
            report.rounds += 1
            tell("planning")
            plan = await self._plan(campaign, ask, report)
            if not plan:
                report.stopped = "brain"
                break
            report.audience = plan["audience"] or report.audience
            queries = [q for q in plan["queries"] if q not in report.queries][:QUERIES_PER_ROUND]
            report.queries += queries
            tell("searching")
            companies = await self._search(queries, seen, report)
            report.checked += len(companies)
            tell("judging")
            accepted = await self._judge(companies, report.audience, ask, report)
            tell("reading sites")
            for company in accepted:
                if report.found >= count:
                    break
                pid = await self._take_one(company)
                if not pid:
                    self._reject(report, company["domain"], "contact",
                                 "no new person there with a verified address")
                else:
                    report.prospect_ids.append(pid)
                    report.found += 1
                    tell("adding")
        if not report.stopped:
            report.stopped = "done" if report.found >= count else "exhausted"
        if report.prospect_ids:
            ids = list(campaign.prospect_ids) + report.prospect_ids
            await self.state.update_campaign(campaign.id, prospect_ids_json=json.dumps(ids),
                                             status="draft")
            await self.state.log_action("prospects_found", "prospect_hunt", {
                "campaign_id": campaign.id, "found": report.found, "wanted": count})
        await self.state.log_action("prospects_search", "prospect_hunt", {
            "campaign_id": campaign.id, "found": report.found, "checked": report.checked,
            "country": ask["country"], "queries": report.queries,
            "rejected": report.rejected[-100:], "skipped": report.skipped[-100:]})
        tell("finished")
        return report

    @staticmethod
    def _reject(report: HuntReport, domain: str, by: str, why: str):
        report.rejected.append({"domain": domain, "by": by, "why": why})
        logger.info(f"Find prospects: {domain} rejected ({by}): {why}")

    @staticmethod
    def _skip(report: HuntReport, domain: str, why: str):
        report.skipped.append({"domain": domain, "why": why})
        logger.info(f"Find prospects: {domain} left out: {why}")

    async def _campaign(self, campaign_id: str):
        for status in ("draft", "active", "paused"):
            for c in await self.state.get_campaigns_by_status(status):
                if c.id == campaign_id:
                    return c
        return None

    async def _plan(self, campaign, ask: dict, report: HuntReport) -> dict | None:
        first = campaign.sequence[0] if campaign.sequence else None
        offer = f"Subject: {first.subject}\n\n{first.body}"[:1500] if first else ""
        rejected = "\n".join(f"- {r['domain']} ({r['by']}): {r['why']}"
                             for r in report.rejected[-20:]) or "(none yet)"
        prompt = f"""You plan a search for new companies to email for one outreach campaign.

Campaign: {campaign.name}
Its first email (what is offered):
{offer}

Wanted: companies in {ask['country'] or 'any country'} (spread the searches across the places), whose customers are served in {ask['language'] or 'any language'}.
The user's description of the companies to find: {ask['description'] or '(none)'}

Searches already run (do not repeat them): {json.dumps(report.queries, ensure_ascii=False)}
Companies the judges rejected so far, and why (steer away from these):
{rejected}

Write the audience in one or two sentences, then {QUERIES_PER_ROUND} web searches that would
find the companies' own websites (not directories, marketplaces, news or job boards).
Write the searches in {ask['language'] or 'the language of the country'}, naming places in {ask['country'] or 'the country'}.
Answer as {{"audience": "...", "queries": ["...", "..."]}}."""
        out = await self.brain.think_json(prompt, agent="prospect_hunt", task="plan")
        if not isinstance(out, dict):
            return None
        queries = [str(q).strip()[:150] for q in out.get("queries") or [] if str(q).strip()]
        if not queries:
            return None
        return {"audience": str(out.get("audience") or "")[:500], "queries": queries}

    async def _search(self, queries: list[str], seen: set[str], report: HuntReport) -> list[dict]:
        s = self.scout
        s._queries_this_cycle = 0
        companies = []
        for q in queries:
            results = await s._web_search(q)
            if not results:
                self._skip(report, q, "the search returned nothing")
            for url, _ in results:
                domain = (s._extract_domain(url) or "").lower()
                if not domain or domain in seen:
                    continue
                seen.add(domain)
                if s._do_not_contact_entry(domain):
                    self._skip(report, domain, "on your never-email list")
                    continue
                if not s._is_candidate_domain(domain):
                    self._skip(report, domain, "not a company site (a directory, network or news site)")
                    continue
                if await self.state.company_exists(domain):
                    self._skip(report, domain, "already in Companies")  # maybe already written to
                    continue
                info = await s._scrape_company_info(domain)
                if not info.get("description"):
                    info["description"] = page_text(info.get("_homepage_html", ""))
                info.update(domain=domain, source_url=url)
                companies.append(info)
        return companies

    async def _judge(self, companies: list[dict], audience: str, ask: dict,
                     report: HuntReport) -> list[dict]:
        accepted = []
        for i in range(0, len(companies), JUDGE_BATCH):
            batch = companies[i:i + JUDGE_BATCH]
            fit = await self._verdicts("judge_fit", batch, f"""You judge whether each company below is a real potential customer for this offer.
Audience: {audience}
The user's description: {ask['description'] or '(none)'}
Reject directories, marketplaces, agencies reselling to the audience, news sites, job boards,
public bodies and companies too big or too unlike the audience. Wanted market: {ask['country']}, {ask['language']}.""")
            market = await self._verdicts("judge_market", batch, f"""You judge whether each company below is based in {ask['country'] or 'the wanted country'} and serves
its customers in {ask['language'] or 'the wanted language'}. Use the domain, the name and the site's own words.
When the evidence is unclear, reject.""")
            for c in batch:
                d = c["domain"]
                for by, verdicts in (("fit", fit), ("market", market)):
                    ok, why = verdicts.get(d, (False, "the judge gave no verdict"))
                    if not ok:
                        self._reject(report, d, by, why)
                        break
                else:
                    accepted.append(c)
        return accepted

    async def _verdicts(self, task: str, batch: list[dict], instructions: str) -> dict:
        listing = "\n".join(
            f"- domain: {c['domain']}\n  name: {fence(c.get('name', ''), 'website')}\n"
            f"  about: {fence(c.get('description', ''), 'website')}" for c in batch)
        prompt = f"""{instructions}

{UNTRUSTED_RULE}

Companies:
{listing}

Answer as a list: [{{"domain": "...", "ok": true or false, "why": "a few words"}}], one per company."""
        out = await self.brain.think_json(prompt, agent="prospect_hunt", task=task)
        if isinstance(out, dict):    # the list, wrapped in an object
            out = next((v for v in out.values() if isinstance(v, list)), [out])
        verdicts = {}
        for v in out if isinstance(out, list) else []:
            if isinstance(v, dict) and v.get("domain"):
                verdicts[str(v["domain"]).lower()] = (v.get("ok") is True,
                                                      str(v.get("why") or "")[:120])
        return verdicts

    async def _take_one(self, company: dict) -> str:
        s, d = self.scout, company["domain"]
        name = company.get("name") or d
        company_id = await s._ensure_company(
            name=name, domain=d, website=company.get("website", f"https://{d}"),
            description=company.get("description", ""), source=SOURCE,
            source_url=company.get("source_url", ""))
        for p in await s._contacts_from_company(company_id=company_id, domain=d,
                                                company_name=name, industry="", source=SOURCE):
            email = (p.email or "").strip().lower()
            if p.email_status != "verified" or not email:
                continue    # the sender never sends anything else
            if await self.state.get_prospect_by_email(email) or await self.state.is_suppressed(email):
                continue
            p.status = "queued"   # not "new": the writer drafts its own campaign for those
            return await self.state.add_prospect(p)
        return ""
