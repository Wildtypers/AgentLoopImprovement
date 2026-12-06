"""Voice and dial catalog from the steering reference."""

EMOTIONS = {
    **dict.fromkeys((
        "affectionate", "aggressive", "amazed", "angry", "apologetic", "confident", "curious",
        "elated", "enthusiastic", "enunciate", "excited", "flirtatious", "frustrated", "humorous",
        "joyful", "panicked", "playful_animated", "playful_chill", "sad", "sarcastic", "serene",
        "skeptical", "sympathetic", "terrified", "tired", "whisper", "angry_wow",
    ), (0.0, 1.0)),
    "whisper_wow": (0.0, 1.25),
    "serene_wow": (0.0, 1.5),
    "laugh_wow": (0.0, 4.0),
}

ACCENTS = {
    f"accent_{name}": (0.0, 1.0) for name in (
        "australia", "england", "hongkong", "india", "ireland", "malaysia", "newzealand",
        "philippines", "scotland", "singapore", "southafrica", "wales", "westindies",
    )
}

CHARACTERS = {
    **dict.fromkeys((
        "chipmunks", "deep_authoritative", "dr_evil", "dr_strangelove", "horse_announcer",
        "nervous", "old_timey_radio", "plugged_nose",
    ), (0.0, 1.0)),
    **dict.fromkeys(("cowboy", "golf_announcer", "stadium_announcer"), (0.0, 1.5)),
    **dict.fromkeys(("auctioneer", "drunk_cowboy", "out_of_breath"), (0.0, 2.0)),
    "drunk": (0.0, 3.0),
    "phone": (0.0, 0.5),
    "underwater": (0.0, 0.5),
}

VOICES = [
    f"flux-{name}-en" for name in (
        "alexis", "bree", "brittany", "brooke", "bruce", "clark", "cliff", "cole", "colin", "conor",
        "deepa", "donovan", "drew", "elise", "gemma", "hal", "haley", "hannah", "harriet", "heather",
        "hendrik", "jack", "kai", "kelsey", "kit", "krista", "luke", "maeve", "marcelo", "marcus",
        "meena", "meghan", "miles", "naveen", "nora", "paige", "priya", "renee", "robbie", "robyn",
        "rufus", "russ", "sean", "sharon", "sienna", "steve", "tanner", "tara", "wade", "wes",
    )
]
PACE_RANGE = (0.7, 1.4)

_GROUPS = {"emotion": EMOTIONS, "accent": ACCENTS, "character": CHARACTERS}


def group(name: str) -> str | None:
    """Return the group for a dial in the catalog."""
    return next((kind for kind, dials in _GROUPS.items() if name in dials), None)


def clamp(name: str, gain: float) -> float | None:
    """Clamp the gain to the range for the named dial."""
    kind = group(name)
    if kind is None:
        return None
    lower, upper = _GROUPS[kind][name]
    return max(lower, min(upper, gain))
