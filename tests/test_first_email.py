"""Email 1 introduces the sender and carries the links in the same email."""

from types import SimpleNamespace

import pytest

from sellbird.agents.writer import Writer
from sellbird.config import compliance_notice, ComplianceConfig
from sellbird.email_style import style_problems
from tests.test_writer_email_rules import (  # noqa: F401  (state is a fixture)
    RULES, RecordingBrain, prospect, state, writer,
)

VIDEO = "https://www.youtube.com/watch?v=abc_123"
PAGE = "https://acme.example/features.html"


def config(entry="", domains=()):
    return SimpleNamespace(
        channels=SimpleNamespace(email=SimpleNamespace(
            provider="gmail", require_approval=True, link_domains=list(domains))),
        product=SimpleNamespace(name="Fleet", description="D", key_benefits=[], pricing="",
                                offer=SimpleNamespace(entry=entry)),
        persona=SimpleNamespace(name="Ana Ruiz", company="Acme", role="Fundadora de Acme", tone="t"),
        writer=SimpleNamespace(humanizer=False, email_rules=""),
    )


def built(cfg, rules=""):
    w = Writer(RecordingBrain(None), None, cfg)
    w.skills, w.email_rules = "", rules
    return w


BODY = "Hola Sam,\n\nTu web no muestra precios. Soy Ana Ruiz, de Fleet, una red de IA propia. ¿Te muestro más?"


@pytest.mark.asyncio
async def test_email_one_carries_the_links_and_a_full_sign_off():
    cfg = config(entry=f"El vídeo {VIDEO} y las funciones {PAGE}.")
    out = await built(cfg)._keep_to_rules({"subject": "tu web", "body": BODY}, step=1)
    assert out["body"] == (BODY + f"\n\n{VIDEO}\n{PAGE}\n\nAna Ruiz\nFundadora de Acme\nacme.example")
    # The Sender checks the finished email again: the links must not trip it.
    assert style_problems(out["subject"], out["body"], step=1) == []


@pytest.mark.asyncio
async def test_links_and_sign_off_the_model_wrote_are_not_repeated():
    cfg = config(entry=VIDEO)
    body = f"{BODY}\n\nVídeo: {VIDEO}\n\nAna Ruiz\nFundadora de Acme"
    out = await built(cfg, "")._keep_to_rules({"subject": "tu web", "body": body}, step=1)
    assert out["body"].count(VIDEO) == 1 and out["body"].count("Ana Ruiz\n") == 1


@pytest.mark.asyncio
async def test_the_website_comes_from_your_link_domains_when_no_link_names_it():
    out = await built(config(domains=["acme.example"]))._keep_to_rules(
        {"subject": "tu web", "body": BODY}, step=1)
    assert out["body"].endswith("Fundadora de Acme\nhttps://acme.example")


@pytest.mark.asyncio
async def test_follow_ups_keep_the_first_name_only():
    out = await built(config(entry=VIDEO))._keep_to_rules(
        {"subject": "otra idea", "body": "Sam, tu web sigue igual. ¿Hablamos?"}, step=2)
    assert out["body"] == "Sam, tu web sigue igual. ¿Hablamos?\n\nAna"


@pytest.mark.asyncio
async def test_operator_rules_still_win():
    out = await built(config(entry=VIDEO), RULES)._keep_to_rules(
        {"subject": "tu web", "body": BODY}, step=1)
    assert out["body"] == BODY


@pytest.mark.asyncio
async def test_both_prompts_ask_to_introduce_yourself_and_write_the_links(state):
    for rules in ("", RULES):
        brain = RecordingBrain({"subject": "hi", "body": "Hi"})
        w = writer(brain, state, rules)
        w.config.product.offer = SimpleNamespace(entry=VIDEO)
        await w._write_personal_email(await prospect(state, first=f"Ana{len(rules)}"))
        await w._write_sequence([await prospect(state, first=f"Eva{len(rules)}")])
        for prompt in brain.prompts:
            assert ("INTRODUCE YOURSELF" in prompt) is (rules == "")
            assert "Don't name the product" not in prompt
            if not rules:
                assert VIDEO in prompt.split("INTRODUCE YOURSELF")[1] and "¿" in prompt


@pytest.mark.asyncio
async def test_persona_rules_and_product_are_read_again_each_run(state, tmp_path):
    from sellbird.config import load_config
    path = tmp_path / "sellbird.yaml"
    text = ("persona: {name: Old, company: C, role: R, email: a@b.example, linkedin: '', tone: t}\n"
            "product: {name: P, description: D, pricing: x, key_benefits: [], objection_responses: {}}\n"
            "icp: {industries: [], company_size: Any, titles: [], geography: [], hiring_signals: []}\n")
    path.write_text(text, encoding="utf-8")
    cfg = load_config(str(path))
    path.write_text(text.replace("Old", "New") + f"writer: {{email_rules: {tmp_path / 'r.md'}}}\n",
                    encoding="utf-8")
    (tmp_path / "r.md").write_text("Be brief.", encoding="utf-8")
    w = Writer(RecordingBrain(None), state, cfg)
    w.brain.load_skills_for_agent = lambda name: ""
    await w.run()
    assert cfg.persona.name == "New" and w.email_rules == "Be brief."


def test_an_address_that_is_only_a_number_is_called_out():
    cfg = SimpleNamespace(channels=SimpleNamespace(email=SimpleNamespace(enabled=True)),
                          compliance=ComplianceConfig(postal_address="97115"))
    assert "97115" in compliance_notice(cfg)
