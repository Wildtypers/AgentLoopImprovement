"""Check the live order's local checkout and feedback decisions."""

import pytest

from cafe.contract import LineItem, Utterance
from cafe.review.live_order import (MAX_ITEM_QTY, RATING_DISSATISFIED, RATING_SATISFIED, RATING_UNRATED, LiveOrder,
                                    parse_items)
from cafe.scoring import order_profit, order_sat


def test_explicitly_happy_customer_closes_even_when_they_say_what_they_wanted():
    order = LiveOrder(phase="feedback")
    reply = order.resolve("That’s exactly what I wanted, I’m happy with it.")

    assert order.snapshot() == {"phase": "closed", "outcome": "satisfied"}
    assert "?" not in reply


@pytest.mark.parametrize("text", ["Never mind the extra shot.", "Don’t cancel my order."])
def test_canceling_an_add_on_or_protecting_the_order_does_not_end_it(text):
    order = LiveOrder()
    assert order.resolve(text) is None
    order.resolve(text, "CONTINUE | The coffee stays on your order.")

    assert order.snapshot() == {"phase": "ordering", "outcome": None}


@pytest.mark.parametrize(
    ("question", "answer"),
    [("Anything else?", "No thanks."), ("Is that your complete order?", "Yes, thanks.")],
)
def test_bare_checkout_answer_uses_the_agents_last_question(question, answer):
    order = LiveOrder()
    assert order.resolve("One drip coffee, please.", question) == question
    reply = order.resolve(answer, "One drip coffee comes to $3.50.")

    assert order.snapshot() == {"phase": "feedback", "outcome": None}
    assert reply == "One drip coffee comes to $3.50. Are you happy with your order?"


MENU = {
    "latte": {"price": 5.25, "cost": 2.65, "category": "drink"},
    "oat_milk": {"price": 0.85, "cost": 0.55, "category": "addon"},
}
LINES = [
    Utterance("customer", "One latte, please."),
    Utterance("cafe", "One latte is $5.25.", {"excited": 0.8}),
    Utterance("customer", "That's all."),
    Utterance("cafe", "One latte comes to $5.25. Are you happy with your order?"),
]


def test_checkout_records_validated_items():
    order = LiveOrder(upsell_used=True)
    order.resolve("One latte, please.", "OFFER | One latte. Would you like to add oat milk?")
    order.resolve("That's all.", "CHECKOUT | One latte with oat milk comes to $6.10.")
    assert order.reached_checkout

    order.record_items('Sure: [{"item": "latte", "qty": 40}, {"item": "oat_milk"}, {"item": "pizza", "qty": 1},'
                       ' {"item": "latte", "qty": "two"}, "junk"]', MENU)

    assert order.items == [LineItem("latte", MAX_ITEM_QTY, 5.25, 2.65, False), LineItem("oat_milk", 1, 0.85, 0.55, True)]
    assert parse_items("no JSON here", MENU, True) == []
    assert parse_items('[{"item": "oat_milk", "qty": 1}]', MENU, False)[0].was_upsell is False


@pytest.mark.parametrize(("feedback", "rating"), [
    ("Yes, I'm happy with my order.", RATING_SATISFIED),
    ("No, I'm not happy with my order.", RATING_DISSATISFIED),
    ("Thanks.", RATING_UNRATED),
])
def test_outcome_maps_to_a_completed_rating(feedback, rating):
    order = LiveOrder()
    order.resolve("One latte, please.", "CONTINUE | One latte is $5.25.")
    order.resolve("That's all.", "CHECKOUT | One latte comes to $5.25.")
    order.resolve(feedback)
    order.items = parse_items('[{"item": "latte", "qty": 1}]', MENU, order.upsell_used)
    lines = [*LINES, Utterance("customer", feedback), Utterance("cafe", "Thanks for stopping by!")]

    result = order.to_result(lines)

    assert order.phase == "closed"
    assert (result.completed, result.rating, result.turns, result.persona_id) == (True, rating, 6, None)
    assert result.items == [LineItem("latte", 1, 5.25, 2.65, False)]
    assert result.review_text == feedback
    assert order_sat(result) > 0 and order_profit(result) == pytest.approx(2.6)


def test_ending_before_checkout_is_a_walkout():
    order = LiveOrder()
    order.resolve("One latte, please.", "CONTINUE | One latte is $5.25.")
    order.resolve("Never mind, I have to go.", "END | No problem, goodbye.")
    order.items = parse_items('[{"item": "latte", "qty": 1}]', MENU, False)

    result = order.to_result([*LINES[:2], Utterance("customer", "x" * 300)])

    assert order.phase == "closed" and not order.reached_checkout
    assert (result.completed, result.rating, result.items, result.turns) == (False, None, [], 3)
    assert result.review_text == "x" * 180
    assert order_sat(result) == order_profit(result) == 0
