"""Run a text conversation and score the customer's final reaction."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from random import Random

from cafe.contract import LineItem, Mode, OrderResult, Persona, Profile, Utterance

from .cafe_agent import cafe_line, cafe_system_prompt, generated_cafe_line, item_label
from .customer import Customer, customer_text, review_text
from .hidden_rule import accepts_upsell, rating_from_mood, upsell_reaction
from .personas import BUDGET_LIMITS


@dataclass(frozen=True)
class _Exchange:
    cafe: str
    customer: str
    offer_reaction: float = 0.0
    final: bool = False


def _order_plan(profile: Profile, persona: Persona, menu: dict, rng: Random) -> tuple[list[_Exchange], list[LineItem]]:
    if not persona.intent:
        raise ValueError("A persona must have at least one intended item.")
    items = [LineItem(name, qty, menu[name]["price"], menu[name]["cost"])
             for name, qty in Counter(persona.intent).items()]
    names = ", ".join(f"{item.qty} {item_label(item.item)}" for item in items)
    exchanges = [
        _Exchange("Hi, what can I get for you?", f"I'd like {names}, please."),
        _Exchange(f"I've got {names}. Is that everything you came in for?", "Yes, that's everything."),
    ]
    total = sum(item.price * item.qty for item in items)
    add_ons = [name for name, item in menu.items() if item["category"] == "addon"]
    if add_ons and rng.random() < profile.upsell_level:
        name = rng.choice(add_ons)
        extra = menu[name]
        affordable = total + extra["price"] <= BUDGET_LIMITS[persona.budget]
        accepted = accepts_upsell(persona, profile.upsell_level, rng) and affordable
        response = f"Yes, please add the {item_label(name)}." if accepted else "No thanks, just my order."
        exchanges.append(_Exchange(f"Would you like to add {item_label(name)} for ${extra['price']:.2f}?", response,
                                   upsell_reaction(persona, profile.upsell_level)))
        if accepted:
            items.append(LineItem(name, 1, extra["price"], extra["cost"], was_upsell=True))
            total += extra["price"]
    exchanges.append(_Exchange(f"Your total is ${total:.2f}. Thanks for coming in!", "That sounds good, thank you.",
                               final=True))
    return exchanges, items


class _Dialogue:
    def __init__(self, profile, persona, menu, rng, client, model_name):
        self.profile = profile
        self.customer = Customer(persona)
        self.rng = rng
        self.client = client
        self.model_name = model_name
        self.cafe_prompt = cafe_system_prompt(profile, menu) if client is not None else ""
        self.lines: list[Utterance] = []

    def _record(self, line: Utterance):
        self.lines.append(line)
        self.customer.turn(len(self.lines))

    async def _complete(self, prompt, instruction):
        history = "\n".join(f"{line.speaker}: {line.text}" for line in self.lines)
        response = await self.client.chat.completions.create(model=self.model_name, messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"Dialogue so far:\n{history}\n\nNext action: {instruction}"},
        ])
        return (response.choices[0].message.content or "").strip() if response.choices else ""

    async def cafe_says(self, exchange: _Exchange):
        line = cafe_line(self.profile, exchange.cafe, self.rng)
        if self.client is not None:
            generated = await self._complete(self.cafe_prompt, f"Say this action in your own words with the same "
                                             f"order facts and prices: {line.text}")
            line = generated_cafe_line(self.profile, generated, line)
        self._record(line)
        self.customer.hear(line.dials, self.profile.pace, exchange.offer_reaction)

    async def customer_says(self, text: str, marker: str = ""):
        if self.client is not None:
            action = f"{text} [{marker}]" if marker else text
            generated = await self._complete(self.customer.prompt(), f"Say this action in your own words: {action}")
            text, marker = customer_text(generated, text, marker)
        self._record(Utterance("customer", text))
        return marker

    async def review(self, rating: int | None, reason: str | None) -> str:
        template = review_text(rating, reason)
        if self.client is None:
            return template
        outcome = "the order was abandoned" if rating is None else f"the order earned {rating} out of 5"
        generated = await self._complete(self.customer.prompt(), f"Write a one-line review in your own words. "
                                         f"Outcome: {outcome}. Use this observation: {template}")
        text, _ = customer_text(generated, template)
        return text


async def _simulate(profile, persona, menu, rng, client=None, model_name=None) -> OrderResult:
    exchanges, items = _order_plan(profile, persona, menu, rng)
    dialogue = _Dialogue(profile, persona, menu, rng, client, model_name)
    reason = None
    terminal = ""
    for exchange in exchanges:
        await dialogue.cafe_says(exchange)
        reason = dialogue.customer.leave_reason(len(dialogue.lines))
        if reason:
            if len(dialogue.lines) < persona.patience:
                terminal = await dialogue.customer_says("I need to get going. Thanks anyway.", "LEAVE")
            break
        terminal = await dialogue.customer_says(exchange.customer, "DONE" if exchange.final else "")
        if not terminal:
            reason = dialogue.customer.leave_reason(len(dialogue.lines))
            if reason:
                break

    completed = terminal == "DONE"
    rating = rating_from_mood(dialogue.customer.mood, rng) if completed else None
    review = await dialogue.review(rating, reason)
    return OrderResult(persona.id, completed, len(dialogue.lines), rating, items if completed else [],
                       dialogue.lines, review)


async def simulate_order(profile: Profile, persona: Persona, menu: dict, rng: Random,
                         mode: Mode = "rule") -> OrderResult:
    """Simulate an order, optionally writing its dialogue with the configured LLM."""
    if mode == "rule":
        return await _simulate(profile, persona, menu, rng)
    if mode != "llm":
        raise ValueError(f"Unknown simulation mode: {mode}")

    from kit import llm

    async with llm.client() as client:
        return await _simulate(profile, persona, menu, rng, client, llm.model())
