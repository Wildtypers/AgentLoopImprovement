"""Check the offline investor demo against the real cafe review loop."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from openai import RateLimitError
from starlette.testclient import TestClient

from cafe.review import demo, loop
from cafe.review.dashboard import create_app
from cafe.review.demo import run_demo


async def _collect(scenario="commuter", drink="drip_coffee", review_mode="rule", **options):
    events = []

    async def emit(event):
        events.append(event)

    await run_demo(scenario, drink, review_mode, emit, delay=0, **options)
    return events


def test_demo_tests_adjustments_in_both_directions_on_matched_orders(monkeypatch):
    simulate_order = loop.simulate_order
    cases = {}

    async def record(profile, persona, menu, rng, mode):
        random_state = rng.getstate()
        result = await simulate_order(profile, persona, menu, rng, mode)
        cases.setdefault(profile.version, []).append((persona, random_state, result))
        return result

    monkeypatch.setattr(loop, "simulate_order", record)
    events = asyncio.run(_collect())
    trials = [event for event in events if event["type"] == "trial_score"]
    before, after = (event for event in events if event["type"] == "trial")
    first_review, = (event for event in events if event["type"] == "review")
    finished = events[-1]

    assert finished["type"] == "finished"
    assert finished["trials_run"] == len(trials) == len(cases)
    assert finished["rounds_run"] == max(trial["round"] for trial in trials) > 1
    assert [trial["day"] for trial in trials] == list(range(1, len(trials) + 1))
    first_round_paces = [trial["profile"]["pace"] for trial in trials
                         if trial["round"] == 1 and trial["base_day"] == 1]
    assert min(first_round_paces) < before["profile"]["pace"] < max(first_round_paces)

    winner = max(trials, key=lambda trial: (trial["summary"]["valid"], trial["summary"]["objective"]))
    assert finished["winner_day"] == after["day"] == winner["day"]
    assert finished["profile"] == after["profile"] == winner["profile"]
    assert winner["summary"]["objective"] > trials[0]["summary"]["objective"]
    assert any(trial["base_day"] != 1 and trial["changes"].get("pace") is not None
               for trial in trials if trial["round"] > 1)
    assert (before["slot"], after["slot"]) == ("baseline", "winner")
    assert before["profile"]["version"] == 1
    assert before["customer"] == after["customer"]
    assert before["drink"] == after["drink"]
    assert first_review["source"] == "rule"
    assert first_review["rationale"]
    assert first_review["changes"]["pace"] == pytest.approx(1.2)
    assert first_review["previous_profile"] == before["profile"]
    assert any(trial["profile"]["pace"] == first_review["profile"]["pace"] for trial in trials[1:])

    matched_orders = [case[:2] for case in cases[1]]
    assert len(matched_orders) == demo.DEMO_ORDERS
    for trial in trials:
        orders = cases[trial["profile"]["version"]]
        assert [case[:2] for case in orders] == matched_orders
        assert trial["summary"]["n_orders"] == len(orders)
        assert trial["completed_orders"] == sum(case[2].completed for case in orders)

    results = [event for event in events if event["type"] == "result"]
    assert [result["slot"] for result in results] == ["baseline", "winner"]
    for result in results:
        trial = trials[result["day"] - 1]
        assert result["summary"] == trial["summary"]
        featured = cases[trial["profile"]["version"]][0][2]
        assert result["order"]["completed"] == featured.completed
        messages = [(event["speaker"], event["text"], event["dials"]) for event in events
                    if event["type"] == "utterance" and event["slot"] == result["slot"]]
        assert messages == [(line.speaker, line.text, line.dials) for line in featured.utterances]


def test_demo_keeps_baseline_when_neither_step_size_improves_the_score(monkeypatch):
    simulate_order = loop.simulate_order
    baseline = loop.initial_profile()

    async def fixed_outcome(profile, persona, menu, rng, mode):
        return await simulate_order(baseline, persona, menu, rng, mode)

    monkeypatch.setattr(loop, "simulate_order", fixed_outcome)
    events = asyncio.run(_collect())
    trials = [event for event in events if event["type"] == "trial_score"]
    finished = events[-1]

    assert len(trials) > 3
    assert len({trial["summary"]["objective"] for trial in trials}) == 1
    assert finished["winner_day"] == 1
    assert finished["profile"] == trials[0]["profile"]
    assert finished["stop_reason"] == "no_improvement"
    assert finished["rounds_run"] == 2
    refined_paces = [trial["profile"]["pace"] for trial in trials if trial["round"] == 2
                     and trial["base_day"] == 1 and "pace" in trial["changes"]]
    assert sorted(refined_paces) == pytest.approx([baseline.pace - 0.05, baseline.pace + 0.05])


def test_dashboard_navigation_and_demo_websocket(tmp_path, monkeypatch):
    monkeypatch.setattr(demo, "DEMO_LINE_SECONDS", 0)
    with TestClient(create_app(tmp_path / "dashboard.db")) as client:
        for path in ("/", "/demo"):
            response = client.get(path)
            assert response.status_code == 200
            assert 'href="/live"' not in response.text
        assert client.get("/live").status_code == 200
        with client.websocket_connect("/ws/demo") as socket:
            assert socket.receive_json()["type"] == "ready"
            socket.send_json({"type": "start", "scenario": "commuter", "drink": "drip_coffee"})
            trials = {}
            while (event := socket.receive_json())["type"] != "finished":
                assert event["type"] != "error"
                if event["type"] == "trial_score":
                    trials[event["day"]] = event
            assert len(trials) == event["trials_run"] > 2
            assert trials[event["winner_day"]]["profile"] == event["profile"]


def test_demo_runs_are_deterministic_and_isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    async def compare():
        return await asyncio.gather(_collect(), _collect())

    first, second = asyncio.run(compare())
    assert first == second
    assert not any(tmp_path.iterdir())


def test_demo_falls_back_when_external_reviewer_is_not_configured(monkeypatch):
    monkeypatch.delenv("CAFE_REVIEW_AGENT_URL", raising=False)
    events = asyncio.run(_collect(review_mode="external"))
    review, = (event for event in events if event["type"] == "review")
    assert review["source"] == "rule" and review["reviewer_error"]
    assert events[-1]["type"] == "finished"


@pytest.mark.parametrize("fail", [False, True])
def test_demo_deepgram_speaks_the_recorded_lines_using_each_trial_profile(monkeypatch, fail):
    from cafe.review.demo_audio import DemoAudio

    calls = []
    closed = []

    class Audio:
        async def render(self, line, profile):
            calls.append((line.speaker, line.text, profile.version, profile.pace))
            if fail:
                raise RuntimeError("Provider-only diagnostic")
            voice = profile.voice if line.speaker == "cafe" else "flux-marcus-en"
            return {"audio": "mock-wav", "audio_voice": voice, "audio_pace": 1.0,
                    "audio_steered": line.speaker == "cafe"}, 0.0

        async def close(self):
            closed.append(True)

    async def make_audio():
        return Audio()

    monkeypatch.setenv("DEEPGRAM_API_KEY", "mock-key")
    monkeypatch.setattr(DemoAudio, "from_env", staticmethod(make_audio))
    events = asyncio.run(_collect(audio=True))
    utterances = [event for event in events if event["type"] == "utterance"]

    assert events[-1]["type"] == "finished"
    assert closed == [True]
    assert len(utterances) > 2
    if fail:
        assert len(calls) == 1
        assert sum(bool(line.get("audio_error")) for line in utterances) == 1
        assert not any(line.get("audio") for line in utterances)
        assert "Provider-only diagnostic" not in str(events)
    else:
        profiles = {event["slot"]: event["profile"] for event in events if event["type"] == "trial"}
        assert calls == [(line["speaker"], line["text"], profiles[line["slot"]]["version"],
                          profiles[line["slot"]]["pace"]) for line in utterances]
        assert all(line["audio"] == "mock-wav" for line in utterances)
        assert {line["audio_voice"] for line in utterances} == {"flux-kit-en", "flux-marcus-en"}


def test_demo_llm_dialogue_rewrites_only_the_two_playbacks_without_changing_scores(monkeypatch):
    simulate_order = loop.simulate_order
    calls = {}
    rewrites = []

    async def record(profile, persona, menu, rng, mode):
        state = rng.getstate()
        result = await simulate_order(profile, persona, menu, rng, mode)
        calls.setdefault(profile.version, []).append((mode, persona, state, result))
        return result

    async def generate_dialogue(order, persona, profile):
        rewrites.append((profile.version, persona, order))
        first, *rest = order.utterances
        rewritten = replace(first, text=f"AI greeting for profile {profile.version}.")
        return replace(order, utterances=[rewritten, *rest])

    monkeypatch.setenv("GEMINI_API_KEY", "mock-key")
    scripted = asyncio.run(_collect())
    monkeypatch.setattr(loop, "simulate_order", record)
    monkeypatch.setattr(demo, "generate_dialogue", generate_dialogue)
    events = asyncio.run(_collect(dialogue_mode="llm"))

    scored = {"trial_score", "result", "finished"}
    assert [event for event in events if event["type"] in scored] == [
        event for event in scripted if event["type"] in scored
    ]
    versions = [event["profile"]["version"] for event in events if event["type"] == "trial"]
    assert rewrites == [(version, calls[version][0][1], calls[version][0][3]) for version in versions]
    for slot, version in zip(("baseline", "winner"), versions, strict=True):
        notice = next(event for event in events if event["type"] == "dialogue" and event["slot"] == slot)
        first_line = next(event for event in events if event["type"] == "utterance" and event["slot"] == slot)
        assert notice["source"] == "llm"
        assert events.index(notice) < events.index(first_line)
        assert first_line["text"] == f"AI greeting for profile {version}."


def test_demo_rate_limit_keeps_orders_reviews_and_audio_running(monkeypatch):
    from cafe.review.demo_audio import DemoAudio

    requests = []
    response = SimpleNamespace(request=SimpleNamespace(headers={}), status_code=429, headers={},
                               history=[], next_request=None)

    async def generate_dialogue(order, persona, profile):
        requests.append(profile.version)
        raise RateLimitError("Provider-only diagnostic", response=response, body=None)

    async def render(line, profile):
        return {"audio": "mock-wav"}, 0.0

    async def close():
        pass

    async def make_audio():
        return SimpleNamespace(render=render, close=close)

    monkeypatch.setenv("GEMINI_API_KEY", "mock-key")
    monkeypatch.setattr(demo, "generate_dialogue", generate_dialogue)
    monkeypatch.setattr(DemoAudio, "from_env", staticmethod(make_audio))
    scripted = asyncio.run(_collect(audio=True))
    events = asyncio.run(_collect(dialogue_mode="llm", audio=True))

    assert requests == [1]
    assert events[-1]["type"] == "finished"
    notices = [event for event in events if event["type"] == "dialogue"]
    assert [(event["slot"], event["source"]) for event in notices] == [("baseline", "rule"), ("winner", "rule")]
    assert "429" in notices[0]["message"]
    assert "Provider-only diagnostic" not in str(events)
    assert [event for event in events if event["type"] != "dialogue"] == scripted


@pytest.mark.parametrize(
    ("scenario", "drink", "review_mode"),
    [
        ("unknown", "drip_coffee", "rule"),
        ("commuter", "unknown", "rule"),
        ("commuter", "drip_coffee", "unknown"),
    ],
)
def test_demo_rejects_invalid_selections(scenario, drink, review_mode):
    with pytest.raises(ValueError):
        asyncio.run(_collect(scenario, drink, review_mode))
