"""Shared types for the adaptive steering cafe. Copied verbatim into all three task branches. Do not edit."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Mode = Literal["rule", "llm"]  # rule = no LLM, deterministic with a seed; llm = uses kit.llm


@dataclass
class Profile:
    """One steering profile. Gains follow STEERING.md section 9; validation lives in Task C."""
    version: int
    voice: str = "flux-kit-en"
    base_dials: dict[str, float] = field(default_factory=dict)       # accent/character, at most 2
    emotion_weights: dict[str, float] = field(default_factory=dict)  # emotion -> gain 0..1, at most 5 > 0
    pace: float = 1.0                                                # 0.7..1.4
    upsell_level: float = 0.5                                        # 0..1


@dataclass
class LineItem:
    item: str          # a key in cafe/menu.json
    qty: int
    price: float       # per unit, dollars
    cost: float        # per unit, dollars
    was_upsell: bool = False


@dataclass
class Utterance:
    speaker: Literal["cafe", "customer"]
    text: str
    dials: dict[str, float] = field(default_factory=dict)  # dials used to speak it (cafe lines only)


@dataclass
class Persona:
    id: int
    budget: Literal["low", "medium", "high"]
    patience: int                                             # max turns before walking out, 4..14
    mood: Literal["rushed", "neutral", "chatty", "grumpy"]
    tone_pref: Literal["warm", "efficient", "playful", "calm"]
    upsell_openness: float                                    # 0..1
    intent: list[str]                                         # menu item keys they came in for


@dataclass
class OrderResult:
    persona_id: int | None      # None for a live (real) customer
    completed: bool             # False = walked out
    turns: int                  # cafe + customer lines
    rating: int | None          # 1..5, None if walked out
    items: list[LineItem]
    utterances: list[Utterance]
    review_text: str = ""       # one-line customer review


@dataclass
class TrialSummary:
    trial_id: int
    day: int
    weight_version_id: int
    n_orders: int
    mean_profit: float
    mean_sat: float
    objective: float
    valid: bool                 # False if mean_sat < SAT_FLOOR
