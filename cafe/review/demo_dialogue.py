"""Render a simulated order's dialogue with one language model request."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from dataclasses import replace

from cafe.contract import OrderResult, Persona, Profile, Utterance
from cafe.sim.cafe_agent import item_label
from kit import llm

from .propose import _first_object


DIALOGUE_TIMEOUT_SECONDS = 20
MAX_TURN_CHARS = 280
_PRICE = re.compile(r"\$\s*\d")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_CUSTOMER_DECISION = re.compile(r"^(?:yes|no)\b", re.IGNORECASE)

_INSTRUCTIONS = (
    "Rewrite the lines of this synthetic cafe conversation as short, natural spoken dialogue. "
    'Return one JSON object shaped as {"turns":[{"speaker":"cafe","text":"..."}]}. '
    "Use the supplied speakers and turn order. A turn with keep_text=true must be copied verbatim. "
    "Use the given mood and pace to guide wording. Preserve the order items, quantities, prices, decisions, "
    "and outcome. Keep product names and numbers in the same turns. Do not add offers, events, tags, or narration."
)


def _keep_text(turn: Utterance, is_last: bool) -> bool:
    return is_last or bool(_PRICE.search(turn.text)) or (
        turn.speaker == "customer" and bool(_CUSTOMER_DECISION.match(turn.text))
    )


def _safe_turn_text(original: str, draft: str, products: set[str]) -> str:
    text = " ".join(draft.split())
    if not text or len(text) > MAX_TURN_CHARS or not text.isprintable() or any(mark in text for mark in "[]<>`"):
        return original
    if Counter(_NUMBER.findall(text)) != Counter(_NUMBER.findall(original)):
        return original
    before, after = original.casefold(), text.casefold()
    if any((product in before) != (product in after) for product in products):
        return original
    return text


async def generate_dialogue(order: OrderResult, persona: Persona, profile: Profile) -> OrderResult:
    """Rephrase the selected order while preserving speakers, dials and scored facts."""
    if not order.utterances:
        raise ValueError("The order has no dialogue to rephrase.")

    last = len(order.utterances) - 1
    locked = [_keep_text(turn, index == last) for index, turn in enumerate(order.utterances)]
    turns = [{"speaker": turn.speaker, "text": turn.text, "keep_text": keep}
             for turn, keep in zip(order.utterances, locked, strict=True)]
    names = {item_label(key).casefold() for key in persona.intent}
    names.update(item_label(item.item).casefold() for item in order.items)
    context = {
        "customer": {"mood": persona.mood, "tone_preference": persona.tone_pref},
        "cafe_pace": profile.pace,
        "outcome": "completed" if order.completed else "walkout",
        "products": sorted(names),
        "turns": turns,
    }
    async with llm.client() as client, asyncio.timeout(DIALOGUE_TIMEOUT_SECONDS):
        response = await client.with_options(max_retries=0).chat.completions.create(
            model=llm.model(),
            messages=[{"role": "system", "content": _INSTRUCTIONS},
                      {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        )

    content = response.choices[0].message.content if response.choices else None
    payload = _first_object(content) if isinstance(content, str) else None
    drafts = payload.get("turns") if payload is not None else None
    if not isinstance(drafts, list) or len(drafts) != len(turns):
        raise ValueError("The dialogue response did not match the simulated conversation.")

    utterances = []
    for turn, draft, keep in zip(order.utterances, drafts, locked, strict=True):
        if not isinstance(draft, dict) or draft.get("speaker") != turn.speaker or not isinstance(draft.get("text"), str):
            raise ValueError("The dialogue response contained an invalid turn.")
        text = turn.text if keep else _safe_turn_text(turn.text, draft["text"], names)
        utterances.append(replace(turn, text=text))
    if utterances == order.utterances:
        raise ValueError("The dialogue response contained no usable revisions.")

    return replace(order, utterances=utterances)
