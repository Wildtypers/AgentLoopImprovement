"""Regression checks for batched, non-authoritative demo dialogue."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from cafe.contract import OrderResult, Persona, Profile, Utterance
from cafe.review import demo_dialogue
from kit import llm


@pytest.fixture
def example():
    order = OrderResult(1, False, 4, None, [], [
        Utterance("cafe", "Hi, what can I get you?", {"excited": 0.8}),
        Utterance("customer", "I would like drip coffee, please."),
        Utterance("cafe", "That will be $3.50.", {"excited": 0.8}),
        Utterance("customer", "I have to leave."),
    ], "The order took too long.")
    persona = Persona(1, "low", 8, "rushed", "calm", 0.2, ["drip_coffee"])
    profile = Profile(version=1, emotion_weights={"excited": 0.8}, pace=1.3, upsell_level=0.9)
    return order, persona, profile


def _mock_llm(monkeypatch, content):
    requests = []

    class Client:
        def __init__(self):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def with_options(self, *, max_retries, **options):
            assert max_retries == 0
            return self

        async def create(self, **options):
            requests.append(options)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    monkeypatch.setattr(llm, "client", Client)
    monkeypatch.setattr(llm, "model", lambda: "mock-model")
    return requests


def test_dialogue_uses_one_completion_and_keeps_the_order_authoritative(example, monkeypatch):
    order, persona, profile = example
    replies = [
        {"speaker": "cafe", "text": "Welcome in. What can I start for you?"},
        {"speaker": "customer", "text": "A drip coffee, please."},
        {"speaker": "cafe", "text": "That will be $35.00."},
        {"speaker": "customer", "text": "Thanks, I will take my drink."},
    ]
    requests = _mock_llm(monkeypatch, json.dumps({"turns": replies}))

    generated = asyncio.run(demo_dialogue.generate_dialogue(order, persona, profile))

    assert len(requests) == 1
    assert requests[0]["model"] == "mock-model"
    assert "I have to leave." in requests[0]["messages"][-1]["content"]
    assert replace(generated, utterances=order.utterances) == order
    assert [line.speaker for line in generated.utterances] == [line.speaker for line in order.utterances]
    assert [line.dials for line in generated.utterances] == [line.dials for line in order.utterances]
    assert generated.utterances[0].text == replies[0]["text"]
    assert generated.utterances[2:] == order.utterances[2:]


def test_dialogue_rejects_malformed_turns_without_retrying(example, monkeypatch):
    order, persona, profile = example
    requests = _mock_llm(monkeypatch, json.dumps({"turns": [{"speaker": "customer", "text": "Hi."}]}))

    with pytest.raises(ValueError):
        asyncio.run(demo_dialogue.generate_dialogue(order, persona, profile))

    assert len(requests) == 1
