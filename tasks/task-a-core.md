# Task A: Core data, scoring and storage

You are one of three agents building the adaptive steering cafe in parallel. **Your job is the foundation:
the shared types, the dial and menu data, the scoring math and the SQLite store.** The other two tasks
(B: simulator, C: review loop) code against the interfaces listed below and stub you until you land, so
**match the signatures exactly.**

Work on branch `cafe/a-core`.

## Your deliverables

### 1. `cafe/__init__.py` and `cafe/contract.py`
Create an empty `cafe/__init__.py`. Copy `cafe/contract.py` exactly from the contract section below.

### 2. `cafe/dials.py`
Transcribe the voices and dials from `STEERING.md` section 9 into the constants in the interface list.
Every dial name and range must match that table. Write ranges as `(min, max)`. Use `0.0` for the emotion
minimum, even though the starters use 0.3. Also add:
- `def clamp(name: str, gain: float) -> float | None`: clamps to the dial's range, and returns `None` for an unknown name.
- `def group(name: str) -> str | None`: returns `"emotion" | "accent" | "character"` or `None`.

### 3. `cafe/menu.json` and `cafe/menu.py`
About 15 items, each `{"price", "cost", "category"}`, where category is `drink | food | addon`. Make margins vary
on purpose. Drip coffee, syrups and extra shots should have high margins. Pastries and sandwiches should
have low ones. Include at least 4 add-ons so upselling matters.
`max_margin_per_order(menu)` = the margin of a reasonable "max" order: the highest-margin drink, the highest-margin food
item and 2 add-ons. Document this choice in a docstring.

### 4. `cafe/scoring.py`
```
profit = sum((price - cost) * qty) over items        (0 if not completed)
sat    = 0.6 * (rating - 1) / 4
       + 0.2 * completed
       + 0.2 * max(0, 1 - turns / TURN_CAP)          (sat = 0 if not completed)
J      = W_PROFIT * mean(profit) / max_margin_per_order(menu) + W_SAT * mean(sat)
valid  = mean(sat) >= SAT_FLOOR
```
Constants at the top of the file: `TURN_CAP = 12`, `W_PROFIT = 0.5`, `W_SAT = 0.5`, `SAT_FLOOR = 0.6`.
Clamp normalised profit to the range 0 to 1. If a day has no orders, `daily_summary` returns zeros with `valid=False`.

### 5. `cafe/store.py`
SQLite via the standard `sqlite3` module. One `Store` class with the methods in the interface list. Tables:

| Table | Columns |
| --- | --- |
| `weight_versions` | `id`, `profile_json`, `created_at`, `review_id` (nullable), `status` (`active` / `retired` / `rejected`) |
| `trials` | `id`, `day`, `weight_version_id`, `source`, `n_orders`, `mean_profit`, `mean_sat`, `objective`, `valid`, `closed_at` |
| `orders` | `id`, `trial_id`, `weight_version_id`, `persona_id`, `completed`, `turns`, `rating`, `profit`, `sat`, `review_text` |
| `order_items` | `order_id`, `item`, `qty`, `price`, `cost`, `was_upsell` |
| `utterances` | `order_id`, `idx`, `speaker`, `text`, `dials_json` |
| `reviews` | `id`, `trial_id`, `input_summary_json`, `proposal_json`, `rationale`, `validated_json`, `accepted`, `created_at` |

Rules:
- `add_order` copies the trial's `weight_version_id` onto the order row, and computes profit and sat with `scoring.py`.
- `activate` sets the old active version to `retired`, so exactly one version is `active`.
- `orders(trial_id)` rebuilds full `OrderResult` objects, including items and utterances.
- Use `Profile` <-> JSON through `dataclasses.asdict` and `Profile(**d)`. Add `profile_to_json` / `profile_from_json` helpers.
- Create the schema on `__init__` with `CREATE TABLE IF NOT EXISTS`. Turn on foreign keys.

### 6. `tests/test_core.py`
At least these tests:
- Every dial in `dials.py` that appears in `STEERING.md` section 9 has the right range. Spot-check 6, including `laugh_wow` (0 to 4.0), `phone` (0 to 0.5) and `drunk` (0 to 3.0).
- Profit and sat on hand-built orders, including a walkout.
- `daily_summary` with known orders gives the expected `objective` and `valid`.
- Store round trip in `:memory:`: version -> activate -> trial -> 3 orders -> close -> `trials()` and `orders()` return equal data.
- Activating a second version retires the first.

## Acceptance check (run this before you open the PR)

```
python -m pytest tests/test_core.py -q          -> all pass
python -c "from cafe.store import Store; from cafe.contract import Profile; s=Store(':memory:'); v=s.add_weight_version(Profile(version=1)); s.activate(v); print(s.active_profile())"
```
The second command prints `(1, Profile(version=1, ...))`.

## Out of scope
The simulator, the LLM, the review logic, the CLI and any UI.

## The project (same in all three task files)

We're building an **adaptive steering cafe** on top of this repo, the Deepgram voice-agent starter
(`kit/`, `voice_agent.py`, `agent_to_agent.py`; read `README.md` and `STEERING.md` section 9).

- A **cafe agent** takes orders using a versioned **steering profile** (voice dials, emotion menu, pace, upsell level).
- Each order is scored for **profit** and **customer satisfaction** and stored in SQLite.
- At the end of each **day** (one trial), a **review agent** reads the stored results and proposes a new profile.
  Code validates it, and it becomes the cafe agent's profile for the next day.
- Data comes first from **synthetic customers** (LLM or rule-based personas with a hidden "best profile"),
  text-only, so we can prove the loop improves before any real customer or voice call.

Full design: https://claude.ai/artifact/BwGjWkmh26cQshEVPFRWC7

The work is split across three agents working **at the same time**, each on its own branch:

| Task | Agent owns | Branch |
| --- | --- | --- |
| A | `cafe/contract.py`, `cafe/dials.py`, `cafe/menu.py`, `cafe/menu.json`, `cafe/scoring.py`, `cafe/store.py`, `tests/test_core.py` | `cafe/a-core` |
| B | `cafe/sim/` (all files), `tests/test_sim.py` | `cafe/b-sim` |
| C | `cafe/review/` (all files), `cafe/run.py`, `cafe/check.py`, `tests/test_review.py` | `cafe/c-review` |

### Ground rules for every agent

1. **Only create or edit the files your task owns.** Do not modify `kit/`, the starters, or another task's files.
   That's what makes the three branches merge without conflicts.
2. **Code against the contract below, not against another agent's code.** If the code you depend on isn't
   on `main` yet, write a small stub/fake of it **inside your own test file** (not in their files).
3. **`cafe/contract.py` is copied verbatim** into every branch, byte for byte, so it merges cleanly. Only Task A may
   change it, and only if it's broken. If you think it needs a change, stop and write the change in your
   branch's PR description instead of making it.
4. Python 3.12, standard library plus what's already in `requirements.txt` (`openai`, `aiohttp`, `python-dotenv`).
   Add `pytest` as a dev-only dependency if needed. No other new dependencies.
5. LLM calls go through `kit.llm.client()` and `kit.llm.model()` (picks Groq / Gemini / OpenAI from `.env`).
   **Every code path must also run with no LLM and no network** (a `mode="rule"` path), so tests are fast and free.
6. Never print, log, or commit API keys or `.env`.
7. Done means: your tests pass with `python -m pytest tests/test_<yours>.py`, your **acceptance check** below passes,
   and you've pushed your branch and opened a PR into `main` that lists anything you stubbed.

### Shared contract: `cafe/contract.py` (copy exactly)

```python
"""Shared types for the adaptive steering cafe. Copied verbatim into all three task branches. Do not edit."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Mode = Literal["rule", "llm"]  # rule = no LLM, deterministic with a seed; llm = uses kit.llm


@dataclass
class Profile:
    """One steering profile. Gains follow STEERING.md section 9; validation lives in Task C."""
    version: int
    voice: str = "flux-kit-en"
    base_dials: dict[str, float] = field(default_factory=dict)       # accent/character, at most 2
    emotion_weights: dict[str, float] = field(default_factory=dict)  # emotion -> gain 0..1, at most 5 > 0
    pace: float = 1.0                                                # 0.7..1.4
    upsell_level: float = 0.5                                        # 0..1


@dataclass
class LineItem:
    item: str          # a key in cafe/menu.json
    qty: int
    price: float       # per unit, dollars
    cost: float        # per unit, dollars
    was_upsell: bool = False


@dataclass
class Utterance:
    speaker: Literal["cafe", "customer"]
    text: str
    dials: dict[str, float] = field(default_factory=dict)  # dials used to speak it (cafe lines only)


@dataclass
class Persona:
    id: int
    budget: Literal["low", "medium", "high"]
    patience: int                                             # max turns before walking out, 4..14
    mood: Literal["rushed", "neutral", "chatty", "grumpy"]
    tone_pref: Literal["warm", "efficient", "playful", "calm"]
    upsell_openness: float                                    # 0..1
    intent: list[str]                                         # menu item keys they came in for


@dataclass
class OrderResult:
    persona_id: int | None      # None for a live (real) customer
    completed: bool             # False = walked out
    turns: int                  # cafe + customer lines
    rating: int | None          # 1..5, None if walked out
    items: list[LineItem]
    utterances: list[Utterance]
    review_text: str = ""       # one-line customer review


@dataclass
class TrialSummary:
    trial_id: int
    day: int
    weight_version_id: int
    n_orders: int
    mean_profit: float
    mean_sat: float
    objective: float
    valid: bool                 # False if mean_sat < SAT_FLOOR
```

### Shared interfaces (who provides what)

**Task A provides**

```python
# cafe/dials.py  (values from STEERING.md section 9)
EMOTIONS: dict[str, tuple[float, float]]    # name -> (min, max)
ACCENTS: dict[str, tuple[float, float]]
CHARACTERS: dict[str, tuple[float, float]]
VOICES: list[str]                           # "flux-<name>-en"
PACE_RANGE: tuple[float, float] = (0.7, 1.4)

# cafe/menu.py
def load_menu(path: str | None = None) -> dict[str, dict]:   # key -> {"price", "cost", "category"}
def max_margin_per_order(menu) -> float                       # used to normalise profit

# cafe/scoring.py
SAT_FLOOR = 0.6
def order_profit(order: OrderResult) -> float                 # sum((price-cost)*qty); 0 if not completed
def order_sat(order: OrderResult) -> float                    # 0..1, formula in task A
def daily_summary(orders: list[OrderResult], menu, trial_id, day, weight_version_id) -> TrialSummary

# cafe/store.py
class Store:
    def __init__(self, path: str = "cafe.db", menu: dict | None = None): ...  # ":memory:" must work; menu defaults to load_menu()
    def add_weight_version(self, profile: Profile, review_id: int | None = None) -> int
    def activate(self, weight_version_id: int) -> None        # exactly one active at a time
    def active_profile(self) -> tuple[int, Profile]
    def profile(self, weight_version_id: int) -> Profile
    def start_trial(self, day: int, weight_version_id: int, source: str = "synthetic") -> int
    def add_order(self, trial_id: int, order: OrderResult) -> int   # computes + stores profit and sat
    def close_trial(self, trial_id: int) -> TrialSummary            # computes + stores daily totals
    def trials(self) -> list[TrialSummary]                          # oldest first
    def orders(self, trial_id: int) -> list[tuple[OrderResult, float, float]]  # (order, profit, sat)
    def add_review(self, trial_id: int, input_summary: dict, proposal: dict,
                   rationale: str, validated: dict, accepted: bool) -> int
```

**Task B provides**

```python
# cafe/sim/__init__.py re-exports these
def make_personas(n: int, seed: int) -> list[Persona]
def hidden_best_profile(personas: list[Persona]) -> Profile      # the profile the hidden rule rewards most for this mix
def profile_distance(a: Profile, b: Profile) -> float            # >= 0; 0 = identical
async def simulate_order(profile: Profile, persona: Persona, menu: dict,
                         rng: random.Random, mode: Mode = "rule") -> OrderResult
def cafe_system_prompt(profile: Profile, menu: dict) -> str      # reused later by the live voice cafe
```

**Task C provides**

```python
# cafe/review/
def validate(proposal: dict, current: Profile) -> tuple[Profile, dict]   # (new profile, what was clamped/dropped)
async def propose(store: Store, trial_id: int, mode: Mode = "rule") -> dict  # {"changes", "rationale", "expected_effect"}
# cafe/run.py   CLI:  python -m cafe.run --days 7 --orders 40 --seed 1 --mode rule
# cafe/check.py CLI:  python -m cafe.check --db cafe.db   -> prints PASS/FAIL per criterion, exit code 0/1
```

### End-to-end pass/fail (after all three merge)

`python -m cafe.run --days 7 --orders 40 --seed 1 --mode rule && python -m cafe.check` passes when:

1. Every order row names its weight version, and every version after the first links to a review.
2. Day-7 objective is at least 10% higher than day 1.
3. `profile_distance(day7_profile, hidden_best) < profile_distance(day1_profile, hidden_best)`.

Repeat with `--seed 2` and `--seed 3`. (The sizes and thresholds are first guesses; keep them as named constants.)

