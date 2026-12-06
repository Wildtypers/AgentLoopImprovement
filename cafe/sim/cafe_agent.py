"""Cafe dialogue and its versioned emotion choices."""

from __future__ import annotations

from random import Random

from cafe.contract import Profile, Utterance


def active_emotions(profile: Profile) -> dict[str, float]:
    return {name: gain for name, gain in profile.emotion_weights.items() if gain > 0}


def item_label(name: str) -> str:
    return name.replace("_", " ").replace("-", " ")


def cafe_system_prompt(profile: Profile, menu: dict) -> str:
    """Spell out the cafe's menu, service, and enabled voice tags."""
    from kit.llm import emotion_rules

    emotions = active_emotions(profile)
    prices = ", ".join(f"{item_label(name)} ${item['price']:.2f}" for name, item in menu.items())
    tags = ", ".join(f"[{name} {gain:g}]" for name, gain in emotions.items())
    lines = [
        "You are the friendly barista at a cafe. Give one short, spoken sentence per turn.",
        f"Menu prices: {prices}.",
        f"Set your speaking pace to {profile.pace:g}. Offer one optional add-on in about "
        f"{profile.upsell_level:.0%} of orders. Respect a decline and confirm the final total.",
    ]
    if emotions:
        lines += [emotion_rules(list(emotions)), f"Use the configured gains exactly: {tags}."]
    return "\n".join(lines)


def cafe_line(profile: Profile, text: str, rng: Random) -> Utterance:
    emotions = active_emotions(profile)
    dials = profile.base_dials.copy()
    if emotions:
        picked, = rng.choices(list(emotions), weights=list(emotions.values()), k=1)
        dials[picked] = emotions[picked]
    return Utterance("cafe", text, dials)


def generated_cafe_line(profile: Profile, generated: str, fallback: Utterance) -> Utterance:
    """Use the model's chosen emotion at the profile's configured gain."""
    from kit.llm import TAG

    text = " ".join(TAG.sub(" ", generated).split())
    if not text:
        return fallback
    emotions = active_emotions(profile)
    match = TAG.match(generated.lstrip())
    selected = match[1].lower() if match else ""
    dials = {**profile.base_dials, selected: emotions[selected]} if selected in emotions else fallback.dials
    return Utterance("cafe", text, dials)
