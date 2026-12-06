"""Synthetic customer mood, line prompts, and short reviews."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from cafe.contract import Persona

from .hidden_rule import WALKOUT_MOOD, initial_mood, line_reaction, turn_reaction


_END_MARKERS = re.compile(r"\[\s*(DONE|LEAVE)\s*\]", re.IGNORECASE)


@dataclass
class Customer:
    persona: Persona
    mood: float = field(init=False)

    def __post_init__(self):
        self.mood = initial_mood(self.persona)

    def turn(self, number: int):
        self.mood += turn_reaction(self.persona, number)

    def hear(self, dials: dict[str, float], pace: float, offer_reaction: float):
        self.mood += line_reaction(self.persona, dials, pace) + offer_reaction

    def leave_reason(self, turns: int) -> str | None:
        if self.mood < WALKOUT_MOOD:
            return "The interaction felt frustrating, so I left."
        if turns >= self.persona.patience:
            return "The order took too long, so I had to leave."
        return None

    def prompt(self) -> str:
        temperament = "frustrated" if self.mood < -0.8 else "pleased" if self.mood > 0.6 else "neutral"
        return (
            f"You are a {self.persona.mood} cafe customer with a {self.persona.budget} budget. "
            f"You prefer {self.persona.tone_pref} service and currently feel {temperament}. "
            "Write one short spoken line, following the supplied action and order details. "
            "Use [DONE] at the end of a successful order and [LEAVE] when you walk out."
        )


def customer_text(generated: str, fallback: str, expected_marker: str = "") -> tuple[str, str]:
    """Resolve the model's terminal marker against the state of the simulated order."""
    markers = [marker.upper() for marker in _END_MARKERS.findall(generated)]
    if markers and markers != [expected_marker]:
        return fallback, expected_marker
    text = " ".join(_END_MARKERS.sub("", generated).split()) or fallback
    return text, markers[0] if markers else expected_marker


def review_text(rating: int | None, reason: str | None) -> str:
    if reason is not None:
        return reason
    return {
        1: "I got my order, but the service made it an unpleasant visit.",
        2: "The order was right, but the service felt awkward.",
        3: "I got what I ordered. The visit was fine.",
        4: "The service felt smooth, and I would come back.",
        5: "Ordering felt effortless. I would happily come back.",
    }[rating]
