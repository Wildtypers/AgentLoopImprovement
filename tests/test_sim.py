"""Offline checks for customer sampling, steering signal, and dialogue."""

import asyncio
import sys
from dataclasses import replace
from random import Random
from statistics import mean
from types import ModuleType, SimpleNamespace

import pytest

from cafe.contract import Persona, Profile
from cafe.sim import cafe_system_prompt, hidden_best_profile, make_personas, profile_distance, simulate_order
from cafe.sim.hidden_rule import IDEALS
from cafe.sim.personas import BUDGET_LIMITS


@pytest.fixture(autouse=True)
def dial_catalog(monkeypatch):
    try:
        import cafe.dials
    except ModuleNotFoundError as exc:
        if exc.name != "cafe.dials":
            raise
        dials = ModuleType("cafe.dials")
        emotions = set().union(*(ideal[0] for ideal in IDEALS.values()), {"angry", "excited"})
        dials.EMOTIONS = dict.fromkeys(emotions, (0.0, 1.0))
        monkeypatch.setitem(sys.modules, "cafe.dials", dials)


@pytest.fixture
def menu():
    try:
        from cafe.menu import load_menu
    except ModuleNotFoundError as exc:
        if exc.name != "cafe.menu":
            raise
        return {
            "drip_coffee": {"price": 3.0, "cost": 0.5, "category": "drink"},
            "latte": {"price": 5.0, "cost": 1.5, "category": "drink"},
            "croissant": {"price": 4.0, "cost": 2.0, "category": "food"},
            "extra_shot": {"price": 1.25, "cost": 0.25, "category": "addon"},
        }
    return load_menu()


def test_personas_reproduce_and_fit_their_budgets(menu):
    first = make_personas(200, 1)
    assert first == make_personas(200, 1)
    assert first != make_personas(200, 2)
    assert len({persona.id for persona in first}) == len(first)
    for persona in first:
        assert 1 <= len(persona.intent) <= 3
        assert 4 <= persona.patience <= 14
        assert 0 <= persona.upsell_openness <= 1
        assert sum(menu[name]["price"] for name in persona.intent) <= BUDGET_LIMITS[persona.budget]


def test_rule_orders_are_deterministic_and_keep_order_facts(menu):
    persona = Persona(3, "high", 14, "neutral", "warm", 0.8, ["drip_coffee", "drip_coffee"])
    profile = Profile(1, base_dials={"accent_ireland": 0.3}, emotion_weights={"sympathetic": 0.6}, upsell_level=0)
    first = asyncio.run(simulate_order(profile, persona, menu, Random(19)))
    second = asyncio.run(simulate_order(profile, persona, menu, Random(19)))

    assert first == second
    assert first.completed and first.persona_id == persona.id
    assert 1 <= first.rating <= 5
    assert first.turns == len(first.utterances) <= persona.patience
    assert len(first.items) == 1
    assert first.items[0].qty == 2 and not first.items[0].was_upsell
    assert first.items[0].price == menu["drip_coffee"]["price"]
    assert first.review_text
    for line in first.utterances:
        expected = {"accent_ireland": 0.3, "sympathetic": 0.6} if line.speaker == "cafe" else {}
        assert line.dials == expected


def test_hidden_profile_has_a_clear_rating_signal(menu):
    personas = make_personas(200, 1)
    good = hidden_best_profile(personas)
    bad = Profile(1, emotion_weights={"angry": 0.9}, pace=1.4, upsell_level=1.0)

    async def order_sample(profile):
        return [await simulate_order(profile, persona, menu, Random(persona.id)) for persona in personas]

    good_orders = asyncio.run(order_sample(good))
    bad_orders = asyncio.run(order_sample(bad))
    good_ratings = [order.rating for order in good_orders if order.completed]
    bad_ratings = [order.rating for order in bad_orders if order.completed]

    assert 1 <= len(good.emotion_weights) <= 5
    assert mean(good_ratings) - mean(bad_ratings) >= 1.0
    assert len(good_ratings) > len(bad_ratings)


def test_profile_distance_is_symmetric_and_ignores_non_scoring_fields():
    a = Profile(1, emotion_weights={"sympathetic": 0.4}, pace=0.9)
    b = Profile(2, emotion_weights={"excited": 0.3}, pace=1.1)

    assert profile_distance(a, a) == 0
    assert profile_distance(a, b) == profile_distance(b, a) > 0
    assert profile_distance(a, replace(a, version=3, voice="flux-tara-en", base_dials={"cowboy": 0.4})) == 0


def test_rushed_customer_walks_out_of_a_long_slow_order(menu):
    persona = Persona(1, "low", 4, "rushed", "efficient", 0.0, ["drip_coffee"])
    profile = Profile(1, emotion_weights={"excited": 0.8}, pace=0.7, upsell_level=1.0)
    order = asyncio.run(simulate_order(profile, persona, menu, Random(2)))

    assert not order.completed
    assert order.rating is None and order.items == []
    assert order.turns == len(order.utterances) == persona.patience
    assert "too long" in order.review_text


def test_prompt_lists_prices_and_only_enabled_tags(menu):
    profile = Profile(1, emotion_weights={"sympathetic": 0.6, "serene": 0}, upsell_level=0.5)
    prompt = cafe_system_prompt(profile, menu)
    assert "[sympathetic 0.6]" in prompt
    assert "serene" not in prompt
    assert f"drip coffee ${menu['drip_coffee']['price']:.2f}" in prompt
    assert "50%" in prompt


def test_llm_dialogue_cannot_change_order_outcome_by_emitting_a_wrong_marker(menu, monkeypatch):
    from kit import llm

    answers = iter((
        "[sympathetic 0.9] What can I get you?", "I'm leaving. [LEAVE]",
        "[sympathetic 0.2] Coffee, right?", "Yes, please.",
        "[sympathetic 0.4] Thanks for coming.", "All good, thanks. [DONE]", "An easy visit.",
    ))

    async def complete(*, model, messages):
        assert model == "mock-model"
        assert "Next action" in messages[-1]["content"]
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=next(answers)))])

    class Client:
        async def __aenter__(self):
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(llm, "client", Client)
    monkeypatch.setattr(llm, "model", lambda: "mock-model")
    profile = Profile(1, emotion_weights={"sympathetic": 0.6}, upsell_level=0)
    persona = Persona(2, "high", 14, "neutral", "warm", 0.8, ["drip_coffee"])
    result = asyncio.run(simulate_order(profile, persona, menu, Random(11), mode="llm"))

    assert result.completed and result.review_text == "An easy visit."
    assert result.utterances[0].dials == {"sympathetic": 0.6}
    assert "drip coffee" in result.utterances[1].text
    assert result.utterances[-1].text == "All good, thanks."
