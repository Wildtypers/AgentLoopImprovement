"""Load the cafe menu and calculate its reference order margin."""

import json
from pathlib import Path


def load_menu(path: str | None = None) -> dict[str, dict]:
    menu_file = Path(path) if path is not None else Path(__file__).with_name("menu.json")
    with menu_file.open(encoding="utf-8") as file:
        return json.load(file)


def max_margin_per_order(menu: dict[str, dict]) -> float:
    """Use one highest-margin drink, one highest-margin food, and the two best add-ons."""
    margins = {"drink": [], "food": [], "addon": []}
    for item in menu.values():
        margins[item["category"]].append(item["price"] - item["cost"])
    drink = max(margins["drink"], default=0.0)
    food = max(margins["food"], default=0.0)
    add_ons = sorted(margins["addon"], reverse=True)[:2]
    return drink + food + sum(add_ons)
