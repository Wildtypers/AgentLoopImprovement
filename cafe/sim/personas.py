"""Generate reproducible synthetic customers with affordable orders."""

from __future__ import annotations

import random

from cafe.contract import Persona


BUDGET_LIMITS = {"low": 8.0, "medium": 14.0, "high": 23.0}
PATIENCE_RANGES = {"rushed": (4, 9), "neutral": (8, 14), "chatty": (10, 14), "grumpy": (6, 11)}
TONE_PREFERENCES = ("warm", "efficient", "playful", "calm")
FIXTURE_MENU = {
    "drip_coffee": {"price": 3.0, "category": "drink"},
    "latte": {"price": 5.0, "category": "drink"},
    "croissant": {"price": 4.0, "category": "food"},
}


def _intent(menu, budget, rng):
    remaining = BUDGET_LIMITS[budget]
    available = {name: item for name, item in menu.items() if item["category"] != "addon"}
    intent = []
    for _ in range(rng.randint(1, 3)):
        affordable = [name for name in available if available[name]["price"] <= remaining]
        if not affordable:
            break
        name = rng.choice(affordable)
        intent.append(name)
        remaining -= available.pop(name)["price"]
    return intent


def _load_menu():
    try:
        from cafe.menu import load_menu
    except ModuleNotFoundError as exc:
        if exc.name != "cafe.menu":
            raise
        return FIXTURE_MENU
    try:
        return load_menu()
    except FileNotFoundError:
        return FIXTURE_MENU


def make_personas(n: int, seed: int) -> list[Persona]:
    """Draw personas from the same pool of traits and menu for a given seed."""
    if n < 0:
        raise ValueError("Persona count must be nonnegative.")
    menu = _load_menu()
    rng = random.Random(seed)
    personas = []
    for persona_id in range(1, n + 1):
        budget = rng.choice(tuple(BUDGET_LIMITS))
        mood = rng.choice(tuple(PATIENCE_RANGES))
        personas.append(Persona(
            id=persona_id, budget=budget, patience=rng.randint(*PATIENCE_RANGES[mood]), mood=mood,
            tone_pref=rng.choice(TONE_PREFERENCES), upsell_openness=round(rng.random(), 2),
            intent=_intent(menu, budget, rng),
        ))
    return personas
