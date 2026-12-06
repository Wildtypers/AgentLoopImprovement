"""Track checkout and customer feedback for one live cafe conversation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


OrderPhase = Literal["ordering", "feedback", "closed"]
OrderOutcome = Literal["satisfied", "dissatisfied", "unrated"]

_CHECKOUT_QUESTION = "Are you happy with your order?"
_FAREWELLS: dict[OrderOutcome, str] = {
    "satisfied": "I'm glad everything looks right. Thanks for stopping by!",
    "dissatisfied": "I'm sorry the order wasn't right. Thanks for letting me know.",
    "unrated": "Thanks for stopping by!",
}
_ACTIONS = "CONTINUE|OFFER|CHECKOUT|SATISFIED|DISSATISFIED|CORRECT|END|UNCLEAR"
_MARKER = re.compile(rf"^\s*(?:\[({_ACTIONS})\](?:\s*[|:])?|({_ACTIONS})\s*[|:])\s*", re.IGNORECASE)
_TAG = re.compile(r"\[[a-z_]+(?:\s+[0-9.]+)?\]", re.IGNORECASE)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")
_NEGATION = re.compile(r"\b(is|are|was|were)n't\b")
_CHECKOUT = re.compile(
    r"\b(?:that(?:'s| is|'ll be| will be)\s+(?:all|everything|it)|that(?:'ll| will)\s+do|"
    r"nothing else|no more|just that|all set|(?:i(?:'m| am)|we(?:'re| are))\s+(?:all\s+)?(?:done|finished)|"
    r"(?:ready to|let's)\s+(?:pay|check\s*out)|check\s*out please|(?:can|may) i (?:pay|get the total)|"
    r"(?:what's|what is) my total|(?:place|confirm) (?:my|the) order)\b"
)
_DECLINE = re.compile(r"^(?:no(?:pe)?(?:[, ]+(?:thanks|thank you))?|i'm (?:good|all set))[.!? ]*$")
_GOODBYE = re.compile(r"(?:^|\bthank(?:s| you)\s+|[,!.]\s*)(?:goodbye|bye(?: bye)?|see you(?: later)?)[.!? ]*$")
_CANCEL = re.compile(
    r"^(?:never mind|i (?:have|need) to (?:go|leave)|"
    r"(?:(?:please|i want to|i(?:'d| would) like to)\s+)?(?:cancel|forget) (?:the |my )?order)[.!? ]*$"
)
_CORRECTION = re.compile(
    r"(?:^|[,!.?]\s+)(?:(?:actually|no)[, ]+)?i (?:said|meant)\s+\w+|"
    r"\b(?:actually|no)[, ]+i wanted\b|"
    r"\b(?:(?:please |(?:could|can) you )?(?:change|swap|replace|remove|fix|correct)\s+\w+|"
    r"(?:actually[, ]+)?make (?:it|that)\s+\w+|(?:can|could) i (?:also )?(?:add|get|have) (?:another|instead)|"
    r"(?:can|could) i (?:get|have) (?:it|that|my drink)\s+\w+|"
    r"add (?:an?|another|one|two|some|the)\s+\w+|instead\s+of|(?:hot|iced|decaf) instead|"
    r"never mind (?:the|my|that) (?!order\b)\w+)\b"
)
_UNHAPPY = re.compile(
    r"\b(?:not (?:very |really |quite |at all )?(?:happy|satisfied|content|good|right|correct|what i (?:want|wanted|asked for))|"
    r"unhappy|dissatisfied|disappointed|unacceptable|(?:that's|it's|this is|the order is) wrong|"
    r"(?:something|order is) wrong|(?:don't|do not) like (?:it|that))\b"
)
_HAPPY = re.compile(
    r"\b(?:i(?:'m| am)\s+(?:very |really |quite )?(?:happy|satisfied|content)|happy with (?:it|my order|the order)|"
    r"(?:that's|it is|it's|everything is) (?:good|great|perfect|right|correct)|sounds (?:good|great|perfect)|"
    r"looks (?:good|great|perfect)|i (?:like|love) (?:it|that)|exactly what i wanted)\b"
)
_ORDER_FEEDBACK = re.compile(r"\b(?:happy|unhappy|satisfied|dissatisfied|content|disappointed) with (?:this|my|the) order\b")
_YES = re.compile(r"^(?:yes|yep|yeah|absolutely|perfect|great|correct|all good)(?:[, ]+(?:thanks|thank you))?[.!? ]*$")
_NO = re.compile(r"^(?:no|nope|not really|not quite)[.!? ]*$")
_THANKS = re.compile(r"^(?:no[, ]+)?(?:thanks|thank you)[.!? ]*$")
_OFFER_WORDING = re.compile(
    r"\b(?:would you like|would you care for|do you want|how about|can i (?:get|offer|recommend|add))\b[^?!.]*"
    r"\b(?:add|add-on|extra|upsell|muffin|pastry|croissant|syrup|cookie|cake|shot)\b"
)
_ASK_MORE = re.compile(r"\b(?:anything|something|what) else\b[^?!.]*\?")
_ASK_COMPLETE = re.compile(
    r"\b(?:is that (?:all|everything|your complete order)|(?:will|would) that be all|"
    r"is (?:your|that) order complete)\b[^?!.]*\?"
)


def _normalise(text: str) -> str:
    text = " ".join(text.casefold().replace("’", "'").split())
    return _NEGATION.sub(r"\1 not", text)


def _unmarked(body: str) -> str:
    return " ".join(_TAG.sub(" ", body).split())


def _summary(body: str) -> str:
    """Use a model's order acknowledgment without its follow-up questions."""
    return " ".join(sentence for sentence in _SENTENCE_BREAK.split(_unmarked(body)) if "?" not in sentence)


def _add_sentence(first: str, second: str) -> str:
    if not first:
        return second
    if first[-1] not in ".!?":
        first += "."
    return f"{first} {second}"


@dataclass
class LiveOrder:
    phase: OrderPhase = "ordering"
    outcome: OrderOutcome | None = None
    upsell_used: bool = False
    upsell_declined: bool = False
    checkout_answer: Literal["yes", "no"] | None = None

    def snapshot(self) -> dict[str, str | None]:
        return {"phase": self.phase, "outcome": self.outcome}

    def _checkout_requested(self, text: str) -> bool:
        checkout = _CHECKOUT.search(text)
        correction = _CORRECTION.search(text)
        if checkout and (not correction or checkout.start() > correction.start()):
            return True
        if self.checkout_answer == "yes":
            return bool(_YES.fullmatch(text))
        if self.checkout_answer == "no":
            return bool(_DECLINE.fullmatch(text))
        return False

    def _sentiment(self, text: str) -> OrderOutcome | None:
        if _UNHAPPY.search(text) or (self.phase == "feedback" and _NO.fullmatch(text)):
            return "dissatisfied"
        if _HAPPY.search(text) or (self.phase == "feedback" and
                                   (_YES.fullmatch(text) or text.rstrip(".!") in {"happy", "satisfied", "content"})):
            return "satisfied"
        return None

    def instruction(self, text: str) -> str:
        """Give the model one short, machine-readable action for its own reply."""
        text = _normalise(text)
        marker = (
            "Begin your reply with exactly one action marker and a vertical bar, then a short spoken line. "
            "Example: CONTINUE | [excited 0.8] What size would you like? "
            "The marker is machine-readable and will be removed before playback. "
        )
        if self.phase == "feedback":
            return marker + (
                "The order was confirmed and the customer was asked whether they're happy with it. "
                "Choose CORRECT for an explicit order change and confirm that change in the spoken line. "
                "Otherwise choose SATISFIED for clear approval, DISSATISFIED for a negative assessment, "
                "END for a goodbye, or UNCLEAR when the answer doesn't say how they feel. "
                "Never make an upsell offer or repeat the satisfaction question."
            )
        if self._checkout_requested(text):
            return marker + (
                "The customer says they're done ordering. Use CHECKOUT. Confirm their current order and its total "
                "if known in one sentence. Skip offers and questions. The app will ask for feedback."
            )
        offers = (
            "Upsells are closed for this order. Use CONTINUE or CHECKOUT as appropriate."
            if self.upsell_used or self.upsell_declined or _DECLINE.fullmatch(text)
            else "You may use OFFER for one optional add-on only if appropriate to the steering profile."
        )
        return marker + (
            "Use CONTINUE while the customer is still choosing items. Use CHECKOUT when they say their order "
            "is complete or decline your final offer. On CHECKOUT summarize their current order and exact total "
            "if known. Skip further offers and questions with CHECKOUT. Use END if they cancel or leave. "
            f"{offers}"
        )

    def _close(self, outcome: OrderOutcome) -> str:
        self.phase, self.outcome = "closed", outcome
        return _FAREWELLS[outcome]

    def resolve(self, text: str, generated: str | None = None) -> str | None:
        """Resolve explicit endings locally or apply the model's single action."""
        if self.phase == "closed":
            return None

        text = _normalise(text)
        correcting = bool(_CORRECTION.search(text))
        leaving = bool(_GOODBYE.search(text) or _CANCEL.fullmatch(text))
        outcome = self._sentiment(text)
        if leaving or (self.phase == "feedback" and outcome and not correcting):
            return self._close(outcome or "unrated")
        if self.phase == "feedback" and not correcting and (_THANKS.fullmatch(text) or self._checkout_requested(text)):
            return self._close("unrated")
        if self.phase == "ordering" and outcome and not correcting and _ORDER_FEEDBACK.search(text) and not self._checkout_requested(text):
            return self._close(outcome)
        if generated is None:
            return None

        match = _MARKER.match(generated)
        action = (match.group(1) or match.group(2)).upper() if match else ""
        spoken = generated[match.end():].strip() if match else generated.strip()

        if self.phase == "feedback":
            if correcting or action == "CORRECT":
                summary = _summary(spoken)
                if self._checkout_requested(text):
                    return _add_sentence(summary or "I've noted the change", _CHECKOUT_QUESTION)
                self.phase, self.upsell_declined, self.checkout_answer = "ordering", True, "yes"
                return _add_sentence(summary or "I can adjust that", "Is that the complete order now?")
            if action == "SATISFIED":
                return self._close("satisfied")
            if action == "DISSATISFIED":
                return self._close("dissatisfied")
            return self._close("unrated")

        if action == "END":
            return self._close(outcome or "unrated")
        if self._checkout_requested(text) or (action == "CHECKOUT" and not correcting):
            summary = _summary(spoken) or "I've noted your order"
            self.upsell_declined = True
            if outcome is not None:
                return _add_sentence(summary, self._close(outcome))
            self.phase = "feedback"
            return _add_sentence(summary, _CHECKOUT_QUESTION)

        if _DECLINE.fullmatch(text):
            self.upsell_declined = True
        if action == "OFFER" or _OFFER_WORDING.search(_unmarked(spoken)):
            if self.upsell_declined or self.upsell_used:
                self.checkout_answer = "yes"
                return "Is your order complete?"
            self.upsell_used = True
            self.checkout_answer = "no"
        elif _ASK_MORE.search(spoken.casefold()):
            self.checkout_answer = "no"
        elif _ASK_COMPLETE.search(spoken.casefold()):
            self.checkout_answer = "yes"
        else:
            self.checkout_answer = None
        return spoken
