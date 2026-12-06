import asyncio
import json
import random
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict
from importlib import import_module
from importlib.util import find_spec
from types import ModuleType

import pytest

from cafe.contract import LineItem, OrderResult, Persona, Profile, TrialSummary, Utterance


@pytest.fixture(autouse=True)
def dial_contract(monkeypatch):
    if find_spec("cafe.dials") is not None:
        return

    dials = ModuleType("cafe.dials")
    dials.EMOTIONS = {
        key: (0.0, 1.0)
        for key in ("affectionate", "confident", "excited", "joyful", "playful_chill", "serene")
    }
    dials.ACCENTS = {"accent_ireland": (0.0, 1.0)}
    dials.CHARACTERS = {"cowboy": (0.0, 1.5), "phone": (0.0, 0.5)}
    dials.VOICES = ["flux-kit-en"]
    dials.PACE_RANGE = (0.7, 1.4)
    groups = {
        "emotion": dials.EMOTIONS,
        "accent": dials.ACCENTS,
        "character": dials.CHARACTERS,
    }

    def group(name):
        return next((kind for kind, values in groups.items() if name in values), None)

    def clamp(name, gain):
        kind = group(name)
        if kind is None:
            return None
        low, high = groups[kind][name]
        return max(low, min(gain, high))

    dials.group = group
    dials.clamp = clamp
    monkeypatch.setitem(sys.modules, "cafe.dials", dials)


class FakeStore:
    def __init__(self, profile, outcomes):
        self.profiles = {1: profile}
        self.active = 1
        self.outcomes = outcomes
        self.summaries = []
        self.open_trials = {}
        self.order_rows = {}
        self.reviews = []
        self.versions_added = []
        self.activations = []

    def add_weight_version(self, profile, review_id=None):
        version_id = len(self.profiles) + 1
        self.profiles[version_id] = profile
        self.versions_added.append((version_id, review_id))
        return version_id

    def activate(self, weight_version_id):
        self.active = weight_version_id
        self.activations.append(weight_version_id)

    def active_profile(self):
        return self.active, self.profile(self.active)

    def profile(self, weight_version_id):
        return self.profiles[weight_version_id]

    def start_trial(self, day, weight_version_id, source="synthetic"):
        trial_id = len(self.order_rows) + 1
        self.order_rows[trial_id] = []
        self.open_trials[trial_id] = (day, weight_version_id)
        return trial_id

    def add_order(self, trial_id, order):
        rows = self.order_rows[trial_id]
        rows.append((order, 2.0 if order.completed else 0.0, 0.75 if order.completed else 0.0))
        return len(rows)

    def close_trial(self, trial_id):
        day, weight_version_id = self.open_trials.pop(trial_id)
        rows = self.orders(trial_id)
        objective, valid = self.outcomes[day]
        n_orders = len(rows)
        summary = TrialSummary(
            trial_id,
            day,
            weight_version_id,
            n_orders,
            sum(row[1] for row in rows) / n_orders,
            sum(row[2] for row in rows) / n_orders,
            objective,
            valid,
        )
        self.summaries.append(summary)
        return summary

    def trials(self, source=None):
        return list(self.summaries)

    def trial_source(self, trial_id):
        return "synthetic"

    def orders(self, trial_id):
        return list(self.order_rows[trial_id])

    def add_review(self, trial_id, input_summary, proposal, rationale, validated, accepted):
        self.reviews.append((trial_id, input_summary, proposal, rationale, validated, accepted))
        return len(self.reviews)


def order(persona_id=1, completed=True):
    return OrderResult(
        persona_id=persona_id,
        completed=completed,
        turns=2,
        rating=4 if completed else None,
        items=[LineItem("coffee", 1, 3.0, 1.0, was_upsell=True)] if completed else [],
        utterances=[Utterance("cafe", "Would you like coffee?", {"excited": 0.6})],
        review_text="Quick service" if completed else "I had to leave",
    )


def closed_trial(store, day, orders):
    trial_id = store.start_trial(day, store.active)
    for result in orders:
        store.add_order(trial_id, result)
    return store.close_trial(trial_id)


@pytest.fixture
def pool():
    return [Persona(index, "medium", 8, "neutral", "warm", 0.5, ["coffee"]) for index in range(8)]


def test_validator_enforces_step_ranges_groups_and_field_count():
    from cafe.review.validate import validate

    current = Profile(4, emotion_weights={"excited": 0.4}, pace=1.38, upsell_level=0.8)
    proposal = {"changes": {
        "emotion_weights": {"excited": 0.9, "imaginary": 0.5, "accent_ireland": 0.3},
        "base_dials": {"phone": 0.5, "joyful": 0.3},
        "pace": 3.0,
        "upsell_level": 0.0,
    }}

    new, report = validate(proposal, current)

    assert new.version == 5
    assert new.emotion_weights == pytest.approx({"excited": 0.6})
    assert new.base_dials == pytest.approx({"phone": 0.2})
    assert new.pace == pytest.approx(1.4)
    assert new.upsell_level == pytest.approx(0.8)
    assert current.emotion_weights == {"excited": 0.4}
    for field in ("imaginary", "accent_ireland", "joyful", "upsell_level"):
        assert field in json.dumps(report["dropped"])
    for field in ("excited", "phone", "pace"):
        assert field in json.dumps(report["clamped"])


def test_validator_keeps_an_emotion_and_caps_active_dials():
    from cafe.review.validate import validate

    current = Profile(1, emotion_weights={"excited": 0.1})
    new, report = validate({"changes": {"emotion_weights": {"excited": 0}}}, current)
    assert any(gain > 0 for gain in new.emotion_weights.values())
    assert "excited" in json.dumps(report)

    current = Profile(
        1,
        base_dials={"accent_ireland": 0.6, "phone": 0.1},
        emotion_weights={"confident": 0.5, "excited": 0.1, "joyful": 0.8, "playful_chill": 0.5, "serene": 0.5},
    )
    new, report = validate({"changes": {
        "base_dials": {"cowboy": 0.8},
        "emotion_weights": {"affectionate": 0.7},
    }}, current)

    assert {key for key, gain in new.emotion_weights.items() if gain > 0} == {
        "confident", "joyful", "playful_chill", "serene", "affectionate",
    }
    assert len(new.base_dials) <= 2
    assert "excited" in json.dumps(report["dropped"])


def test_rule_proposal_is_deterministic_and_works_offline(monkeypatch):
    review = import_module("cafe.review.propose")
    monkeypatch.setenv("CAFE_REVIEW_AGENT_URL", "https://review.example.test")

    async def unexpected_call(*args, **kwargs):
        pytest.fail("Rule mode must not call a network reviewer")

    monkeypatch.setattr(review, "_external_proposal", unexpected_call)
    monkeypatch.setattr(review, "_llm_proposal", unexpected_call)
    store = FakeStore(Profile(1, emotion_weights={"excited": 0.8}, pace=1.3, upsell_level=0.9), {1: (0.4, False)})
    summary = closed_trial(store, 1, [order(), order(2, completed=False)])

    first = asyncio.run(review.propose(store, summary.trial_id, mode="rule"))
    second = asyncio.run(review.propose(store, summary.trial_id, mode="rule"))

    assert first == second
    assert first["changes"]
    assert first["source"] == "rule"
    assert "Quick service" in json.dumps(first["input_summary"])
    assert "I had to leave" in json.dumps(first["input_summary"])


@pytest.mark.parametrize("mode", ["external", "llm"])
def test_external_agent_receives_review_context_and_suggests_a_change(monkeypatch, mode):
    review = import_module("cafe.review.propose")
    url = "https://review.example.test"
    monkeypatch.setenv("CAFE_REVIEW_AGENT_URL", url)
    for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    received = []

    async def external_proposal(endpoint, input_summary, instructions):
        received.append((endpoint, input_summary, instructions))
        return {"changes": {"pace": 1.2}, "rationale": "Reduce rush", "expected_effect": "Improve satisfaction"}

    monkeypatch.setattr(review, "_external_proposal", external_proposal)
    store = FakeStore(Profile(1, emotion_weights={"excited": 0.8}, pace=1.3), {1: (0.4, True)})
    summary = closed_trial(store, 1, [order()])

    proposal = asyncio.run(review.propose(store, summary.trial_id, mode=mode))

    assert len(received) == 1
    endpoint, context, instructions = received[0]
    assert endpoint == url
    assert context == proposal["input_summary"]
    assert "pace" in instructions
    assert proposal["source"] == "external"
    assert proposal["changes"] == {"pace": 1.2}


def test_run_day_saves_results_review_and_one_new_version(monkeypatch, pool):
    loop = import_module("cafe.review.loop")
    concurrent = high_water_mark = 0

    async def simulate_order(profile, persona, menu, rng, mode="rule"):
        nonlocal concurrent, high_water_mark
        assert profile.version == 1
        concurrent += 1
        high_water_mark = max(high_water_mark, concurrent)
        await asyncio.sleep(0)
        concurrent -= 1
        return order(persona.id)

    monkeypatch.setattr(loop, "simulate_order", simulate_order)
    store = FakeStore(Profile(1, emotion_weights={"excited": 0.8}, pace=1.3, upsell_level=0.9), {1: (0.5, True)})

    summary = asyncio.run(loop.run_day(store, 1, pool, {}, random.Random(1), "rule", orders_per_day=5))

    assert 1 <= high_water_mark <= 2
    assert summary.n_orders == 5
    assert summary.weight_version_id == 1
    assert len(store.reviews) == 1
    trial_id, input_summary, _, rationale, validated, accepted = store.reviews[0]
    assert trial_id == summary.trial_id
    assert input_summary and rationale and validated and accepted
    assert store.versions_added == [(2, 1)]
    assert store.activations == [2]
    assert store.active_profile()[1].version == 2


def test_paced_day_reports_order_progress_before_reviewing(monkeypatch, pool):
    loop = import_module("cafe.review.loop")
    store = FakeStore(Profile(1, emotion_weights={"excited": 0.8}, pace=1.3), {1: (0.5, True)})
    statuses = []

    class Status(dict):
        def update(self, **values):
            super().update(**values)
            if "phase" in values:
                statuses.append((self["phase"], self["orders_completed"]))

    async def simulate_order(profile, persona, menu, rng, mode="rule"):
        return order(persona.id)

    monkeypatch.setattr(loop, "simulate_order", simulate_order)
    status = Status()

    async def run():
        clock = asyncio.get_running_loop().time
        start = clock()
        summary = await loop.run_day(
            store, 1, pool, {}, random.Random(1), "rule", orders_per_day=3, day_seconds=0.09, status=status,
        )
        return summary, clock() - start

    summary, elapsed = asyncio.run(run())

    assert elapsed >= 0.085
    assert summary.n_orders == 3
    assert statuses[:3] == [("running", 0), ("running", 1), ("running", 2)]
    assert statuses[-1] == ("reviewing", 3)
    assert status["day_started_at"] < status["day_ends_at"]


@pytest.mark.parametrize("objective,valid,falls_back", [(0.3, True, True), (0.59, True, False), (0.7, False, False)])
def test_reroutes_to_best_profile_only_outside_noise_margin(monkeypatch, pool, objective, valid, falls_back):
    loop = import_module("cafe.review.loop")
    best = Profile(1, emotion_weights={"serene": 0.5}, pace=1.0, upsell_level=0.4)
    store = FakeStore(best, {1: (0.6, True), 2: (objective, valid)})
    closed_trial(store, 1, [order()])
    current = Profile(2, emotion_weights={"excited": 0.8}, pace=1.3, upsell_level=0.9)
    store.activate(store.add_weight_version(current))

    async def simulate_order(profile, persona, menu, rng, mode="rule"):
        assert profile == current
        return order(persona.id)

    async def propose(store, trial_id, mode="rule", **_options):
        return {"changes": {"pace": 1.4}, "rationale": "Try a different pace", "input_summary": {"day": 2}}

    monkeypatch.setattr(loop, "simulate_order", simulate_order)
    monkeypatch.setattr(loop, "propose", propose)

    summary = asyncio.run(loop.run_day(store, 2, pool, {}, random.Random(1), "rule", orders_per_day=3))

    next_id, next_profile = store.active_profile()
    assert summary.weight_version_id == 2
    assert next_id == 3
    assert next_profile.version == 3
    expected_base = best if falls_back else current
    assert next_profile.emotion_weights == expected_base.emotion_weights
    assert next_profile.upsell_level == expected_base.upsell_level
    assert next_profile.pace == pytest.approx(expected_base.pace + 0.1)


class FakeSqliteStore:
    """Persist just the Task A columns the two CLIs read."""

    def __init__(self, path, menu):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS weight_versions (
                    id INTEGER PRIMARY KEY, profile_json TEXT, review_id INTEGER, status TEXT
                );
                CREATE TABLE IF NOT EXISTS trials (
                    id INTEGER PRIMARY KEY, day INTEGER, weight_version_id INTEGER, source TEXT, closed_at TEXT,
                    n_orders INTEGER, mean_profit REAL, mean_sat REAL, objective REAL, valid INTEGER
                );
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY, trial_id INTEGER, weight_version_id INTEGER, persona_id INTEGER
                );
                CREATE TABLE IF NOT EXISTS reviews (id INTEGER PRIMARY KEY, trial_id INTEGER, validated_json TEXT);
            """)

    def query(self, sql, *params):
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(sql, params)
            return cursor.fetchall() if cursor.description else cursor.lastrowid

    def add_weight_version(self, profile, review_id=None):
        return self.query(
            "INSERT INTO weight_versions (profile_json, review_id, status) VALUES (?, ?, 'retired')",
            json.dumps(asdict(profile)), review_id,
        )

    def activate(self, weight_version_id):
        self.query("UPDATE weight_versions SET status = CASE WHEN id = ? THEN 'active' ELSE 'retired' END",
                   weight_version_id)

    def active_profile(self):
        [(version_id,)] = self.query("SELECT id FROM weight_versions WHERE status = 'active'")
        return version_id, self.profile(version_id)

    def profile(self, weight_version_id):
        [(profile,)] = self.query("SELECT profile_json FROM weight_versions WHERE id = ?", weight_version_id)
        return Profile(**json.loads(profile))

    def start_trial(self, day, weight_version_id, source="synthetic"):
        return self.query("INSERT INTO trials (day, weight_version_id, source) VALUES (?, ?, ?)",
                          day, weight_version_id, source)

    def add_order(self, trial_id, result):
        return self.query("""
            INSERT INTO orders (trial_id, weight_version_id, persona_id)
            SELECT id, weight_version_id, ? FROM trials WHERE id = ?
        """, result.persona_id, trial_id)

    def close_trial(self, trial_id):
        self.query("""
            UPDATE trials SET closed_at = 'closed', n_orders = (SELECT COUNT(*) FROM orders WHERE trial_id = ?),
                              mean_profit = 2.0, mean_sat = 0.75, objective = 0.3 + 0.1 * day, valid = 1
            WHERE id = ?
        """, trial_id, trial_id)
        return next(trial for trial in self.trials() if trial.trial_id == trial_id)

    def trials(self, source=None):
        return [TrialSummary(*row) for row in self.query("""
            SELECT id, day, weight_version_id, n_orders, mean_profit, mean_sat, objective, valid
            FROM trials WHERE closed_at IS NOT NULL AND (? IS NULL OR source = ?) ORDER BY day
        """, source, source)]

    def trial_source(self, trial_id):
        [(source,)] = self.query("SELECT source FROM trials WHERE id = ?", trial_id)
        return source

    def orders(self, trial_id):
        return [(order(persona_id), 2.0, 0.75) for (persona_id,) in self.query(
            "SELECT persona_id FROM orders WHERE trial_id = ? ORDER BY id", trial_id,
        )]

    def add_review(self, trial_id, input_summary, proposal, rationale, validated, accepted):
        return self.query("INSERT INTO reviews (trial_id, validated_json) VALUES (?, ?)",
                          trial_id, json.dumps(validated))


def test_cli_resumes_persisted_schedule_and_checks_evaluated_versions(monkeypatch, tmp_path, capsys, pool):
    runner = import_module("cafe.run")
    checker = import_module("cafe.check")
    for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    simulated = []
    evaluated_versions = []
    schedules = []
    closed_databases = []
    run_day = runner.run_day

    async def record_schedule(*args, **kwargs):
        keys = ("resume_trial_id", "orders_per_day", "day_seconds", "started_at")
        schedules.append(tuple(kwargs[key] for key in keys))
        return await run_day(*args, **kwargs)

    async def simulate_order(profile, persona, menu, rng, mode="rule"):
        simulated.append((persona.id, rng.random()))
        if len(simulated) == 3:
            raise ValueError("simulated interruption")
        return order(persona.id)

    def profile_distance(profile, hidden_best):
        evaluated_versions.append(profile.version)
        return abs(profile.pace - hidden_best.pace)

    dependencies = {
        "cafe.menu": {"load_menu": lambda: {}},
        "cafe.sim": {"make_personas": lambda n, seed: pool,
                     "hidden_best_profile": lambda personas: Profile(1, pace=0.8),
                     "profile_distance": profile_distance, "simulate_order": simulate_order},
        "cafe.store": {"Store": FakeSqliteStore},
        "dotenv": {"load_dotenv": lambda path: None},
    }
    for name, attributes in dependencies.items():
        module = ModuleType(name)
        vars(module).update(attributes)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(runner, "run_day", record_schedule)
    monkeypatch.setattr(FakeSqliteStore, "close", lambda store: closed_databases.append(store.path), raising=False)

    path = tmp_path / "cafe.db"
    db_args = ["--db", str(path)]
    with pytest.raises(SystemExit) as interrupted:
        runner.main([*db_args, "--days", "1", "--orders", "4", "--day-hours", "0.00001"])
    assert interrupted.value.code == 1
    assert "simulated interruption" in capsys.readouterr().err
    store = FakeSqliteStore(path, {})
    first_orders = store.query("SELECT * FROM orders ORDER BY id")
    assert len(first_orders) == 2
    assert store.query("SELECT id, closed_at FROM trials") == [(1, None)]
    before_resume = len(simulated)

    assert runner.main([*db_args, "--days", "2", "--orders", "3"]) == 0

    assert schedules[0][0] is None
    assert schedules[1] == (1, *schedules[0][1:])
    assert schedules[2][:3] == (None, 3, 0)
    assert len(simulated) == before_resume + 5
    assert simulated[before_resume] == simulated[2]
    assert store.query("SELECT * FROM orders ORDER BY id LIMIT 2") == first_orders
    assert store.query("SELECT day, n_orders, weight_version_id FROM trials ORDER BY day") == [(1, 4, 1), (2, 3, 2)]
    assert store.active_profile()[1].version == 3
    capsys.readouterr()

    assert checker.main(db_args) == 0
    assert evaluated_versions == [1, 2]
    assert capsys.readouterr().out.count("PASS") == 3

    store.query("UPDATE orders SET weight_version_id = NULL WHERE id = 1")
    assert checker.main(db_args) == 1
    assert "FAIL  Order versions and review lineage" in capsys.readouterr().out
    store.query("UPDATE orders SET weight_version_id = 1 WHERE id = 1")
    store.query("UPDATE weight_versions SET review_id = NULL WHERE id = 2")
    assert checker.main(db_args) == 1
    assert "FAIL  Order versions and review lineage" in capsys.readouterr().out
    store.query("UPDATE weight_versions SET review_id = 1 WHERE id = 2")

    activate = FakeSqliteStore.activate

    def interrupt_activation(self, version_id):
        raise ValueError("simulated activation interruption")

    monkeypatch.setattr(FakeSqliteStore, "activate", interrupt_activation)
    with pytest.raises(SystemExit) as interrupted:
        runner.main([*db_args, "--days", "1", "--orders", "1"])
    assert interrupted.value.code == 1
    assert "simulated activation interruption" in capsys.readouterr().err
    assert store.active_profile()[0] == 3

    monkeypatch.setattr(FakeSqliteStore, "activate", activate)
    assert runner.main([*db_args, "--days", "1", "--orders", "1"]) == 0
    assert store.active_profile()[0] == 4
    assert store.query("SELECT day FROM trials ORDER BY day") == [(1,), (2,), (3,)]
    assert "day 3  v3" in capsys.readouterr().out
    assert closed_databases == [str(path)] * 4


def _scored_order(dial, rating, persona_id=1):
    return OrderResult(persona_id, True, 2, rating, [LineItem("latte", 1, 5.25, 2.65)],
                       [Utterance("cafe", "Hello.", {dial: 0.5}), Utterance("customer", "A latte.")], "fine")


def _real_store(tmp_path, profile):
    from cafe.store import Store

    store = Store(str(tmp_path / "cafe.db"))
    store.activate(store.add_weight_version(profile))
    return store


def _close(store, orders, source="synthetic", day=1):
    version_id = store.active_profile()[0]
    trial_id = store.open_live_trial(version_id) if source == "live" else store.start_trial(day, version_id)
    for result in orders:
        store.add_order(trial_id, result)
    return store.close_trial(trial_id)


def test_trials_filter_by_source_and_review_history_stays_within_a_source(tmp_path):
    review = import_module("cafe.review.propose")
    profile = Profile(1, emotion_weights={"excited": 0.5}, pace=1.0, upsell_level=0.5)
    with closing(_real_store(tmp_path, profile)) as store:
        first_synthetic = _close(store, [_scored_order("excited", 4)], day=1)
        first_live = _close(store, [_scored_order("excited", 4, None)], "live")
        second_synthetic = _close(store, [_scored_order("excited", 4)], day=2)
        second_live = _close(store, [_scored_order("excited", 2, None)], "live")

        assert store.trials("live") == [first_live, second_live]
        assert store.trials("synthetic") == [first_synthetic, second_synthetic]
        assert len(store.trials()) == 4
        assert store.trial_source(second_live.trial_id) == "live"

        proposal = asyncio.run(review.propose(store, second_live.trial_id, mode="rule"))
        recent = [trial["summary"]["trial_id"] for trial in proposal["input_summary"]["recent_trials"]]
        assert recent == [first_live.trial_id]
        assert proposal["input_summary"]["source"] == "live"
        # Live orders have no persona but still count as review examples.
        assert proposal["input_summary"]["best_orders"]

        synthetic = asyncio.run(review.propose(store, second_synthetic.trial_id, mode="rule"))
        assert [trial["summary"]["trial_id"] for trial in synthetic["input_summary"]["recent_trials"]] == [
            first_synthetic.trial_id,
        ]


def test_rule_reviewer_moves_weight_toward_the_better_scoring_emotion(tmp_path):
    review = import_module("cafe.review.propose")
    profile = Profile(1, emotion_weights={"excited": 0.5, "serene": 0.5}, pace=1.0, upsell_level=0.5)
    with closing(_real_store(tmp_path, profile)) as store:
        orders = [_scored_order("serene", 5) for _ in range(3)] + [_scored_order("excited", 2) for _ in range(3)]
        summary = _close(store, orders)

        proposal = asyncio.run(review.propose(store, summary.trial_id, mode="rule"))

    evidence = proposal["input_summary"]["dial_evidence"]
    assert evidence["serene"]["orders"] == evidence["excited"]["orders"] == 3
    assert evidence["serene"]["mean_sat"] > evidence["excited"]["mean_sat"]
    assert proposal["changes"]["emotion_weights"] == pytest.approx({"serene": 0.6, "excited": 0.4})
    assert "serene orders averaged" in proposal["rationale"] and "vs excited" in proposal["rationale"]


def test_rule_reviewer_falls_back_to_hill_climbing_when_data_is_thin(tmp_path):
    review = import_module("cafe.review.propose")
    profile = Profile(1, emotion_weights={"excited": 0.5, "serene": 0.5}, pace=1.0, upsell_level=0.5)
    with closing(_real_store(tmp_path, profile)) as store:
        orders = [_scored_order("serene", 5) for _ in range(2)] + [_scored_order("excited", 2) for _ in range(2)]
        summary = _close(store, orders)

        proposal = asyncio.run(review.propose(store, summary.trial_id, mode="rule"))

    plain = review._rule_proposal(profile, None, False)
    assert proposal["changes"] == plain["changes"]
    assert proposal["rationale"] == plain["rationale"]


def test_llm_mode_saves_cafe_lines_written_by_the_model(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from cafe.menu import load_menu
    from cafe.sim import make_personas
    from kit import llm

    loop = import_module("cafe.review.loop")
    prompts = []

    class StubClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            pass

        @property
        def chat(self):
            return SimpleNamespace(completions=self)

        async def create(self, *, model, messages, **_options):
            system = messages[0]["content"]
            prompts.append(system)
            text = "[serene 0.9] Hello from the barista." if system.startswith("You are the friendly barista") else "Sure."
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])

    monkeypatch.setattr(llm, "client", StubClient)
    monkeypatch.setattr(llm, "model", lambda: "stub-model")
    profile = Profile(1, emotion_weights={"serene": 0.5}, pace=1.0, upsell_level=0.5)
    with closing(_real_store(tmp_path, profile)) as store:
        summary = asyncio.run(loop.run_day(store, 1, make_personas(5, 1), load_menu(), random.Random(1), "llm",
                                           orders_per_day=1, review_mode="rule"))
        [(result, _, _)] = store.orders(summary.trial_id)

    cafe_lines = [line for line in result.utterances if line.speaker == "cafe"]
    assert cafe_lines
    assert all(line.text == "Hello from the barista." and line.dials == {"serene": 0.5} for line in cafe_lines)
    assert any(prompt.startswith("You are the friendly barista") for prompt in prompts)
