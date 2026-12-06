"""Check the live order's local checkout and feedback decisions."""

import pytest

from cafe.review.live_order import LiveOrder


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
