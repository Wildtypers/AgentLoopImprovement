"""Ground-truth steering preferences used only by the synthetic customers."""

from __future__ import annotations

import math
from random import Random

from cafe.contract import Persona, Profile


# Each target gives the ideal emotions, ideal pace, and offer tolerance.
IDEALS = {
    "warm": ({"affectionate": 0.6, "sympathetic": 0.6}, 0.95, 0.6),
    "efficient": ({"confident": 0.7}, 1.15, 0.3),
    "playful": ({"playful_animated": 0.7, "humorous": 0.5}, 1.05, 0.7),
    "calm": ({"serene": 0.6}, 0.85, 0.4),
}
INITIAL_MOOD = {"rushed": -0.15, "neutral": 0.05, "chatty": 0.28, "grumpy": -0.25}
BUDGET_ACCEPTANCE = {"low": 0.48, "medium": 0.72, "high": 0.95}
RUSHED_PACE_OFFSET = 0.1
RUSHED_TURN_LIMIT = 6
RUSHED_TURN_PENALTY = 0.18
GRUMPY_GAIN_THRESHOLD = 0.4
WALKOUT_MOOD = -3.7
MAX_PROFILE_EMOTIONS = 5


def initial_mood(persona: Persona) -> float:
    return INITIAL_MOOD[persona.mood]


def _ideal_pace(persona: Persona) -> float:
    pace = IDEALS[persona.tone_pref][1]
    return pace + RUSHED_PACE_OFFSET if persona.mood == "rushed" else pace


def line_reaction(persona: Persona, dials: dict[str, float], pace: float) -> float:
    """Score the strength and tone of active emotions, plus pace fit."""
    from cafe.dials import EMOTIONS

    ideal = IDEALS[persona.tone_pref][0]
    errors = [0.6 * abs(gain - ideal[name]) if name in ideal else 0.2 + 0.85 * gain
              for name, gain in dials.items() if gain > 0 and name in EMOTIONS]
    mismatch = math.fsum(errors) / len(errors) if errors else 0.42
    change = 0.72 - 1.15 * mismatch - 1.35 * abs(pace - _ideal_pace(persona))
    if persona.mood == "grumpy":
        change -= sum(max(0.0, dials.get(name, 0.0) - GRUMPY_GAIN_THRESHOLD)
                      for name in ("excited", "playful_animated"))
    return max(-1.0, min(1.0, change))


def turn_reaction(persona: Persona, turn: int) -> float:
    return -RUSHED_TURN_PENALTY if persona.mood == "rushed" and turn > RUSHED_TURN_LIMIT else 0.0


def _offer_pressure(persona: Persona, upsell_level: float) -> float:
    return max(0.0, upsell_level - IDEALS[persona.tone_pref][2])


def accepts_upsell(persona: Persona, upsell_level: float, rng: Random) -> bool:
    base = BUDGET_ACCEPTANCE[persona.budget] * (0.15 + 0.85 * persona.upsell_openness)
    return rng.random() < base * max(0.06, 1 - 3.4 * _offer_pressure(persona, upsell_level))


def upsell_reaction(persona: Persona, upsell_level: float) -> float:
    return -min(0.75, 1.8 * _offer_pressure(persona, upsell_level))


def rating_from_mood(mood: float, rng: Random) -> int:
    return max(1, min(5, round(3.3 + 0.9 * mood + rng.uniform(-0.22, 0.22))))


def hidden_best_profile(personas: list[Persona]) -> Profile:
    """Average each hidden ideal and retain the five strongest emotions."""
    if not personas:
        return Profile(version=1, emotion_weights={"sympathetic": 0.6})
    weights = {}
    for persona in personas:
        for name, gain in IDEALS[persona.tone_pref][0].items():
            weights[name] = weights.get(name, 0.0) + gain
    strongest = sorted(weights, key=lambda name: (-weights[name], name))[:MAX_PROFILE_EMOTIONS]
    count = len(personas)
    return Profile(
        version=1, emotion_weights={name: round(weights[name] / count, 2) for name in strongest},
        pace=round(math.fsum(map(_ideal_pace, personas)) / count, 2),
        upsell_level=round(math.fsum(IDEALS[persona.tone_pref][2] for persona in personas) / count, 2),
    )


def profile_distance(a: Profile, b: Profile) -> float:
    fields = sorted(a.emotion_weights.keys() | b.emotion_weights.keys())
    return math.dist([a.pace, a.upsell_level, *(a.emotion_weights.get(name, 0.0) for name in fields)],
                     [b.pace, b.upsell_level, *(b.emotion_weights.get(name, 0.0) for name in fields)])
