# Task C: Review agent, daily loop and pass/fail check

You are one of three agents building the adaptive steering cafe in parallel. **Your job is the learning loop.**
At the end of each day, read the stored results, propose a better steering profile, validate it, make it the
active profile, and run the next day. You also write the CLI that runs N days and the script that checks
pass/fail. Task A (types, store, scoring) and Task B (simulator) are being built at the same time. Code against
the contract below. Until they land, put fakes of `Store` and `simulate_order` **in your own test file**.

Work on branch `cafe/c-review`.

## Your deliverables

### 1. `cafe/review/validate.py`: `validate(proposal, current) -> (Profile, report)`
`proposal["changes"]` is a dict that may contain `base_dials`, `emotion_weights` (partial: only the keys to change),
`pace` and `upsell_level`. Rules, all as named constants:
- At most `MAX_FIELDS_CHANGED = 3` changed fields. Keep the first 3 and drop the rest.
- Drop unknown dial names (use `cafe.dials.group`). Emotions only in `emotion_weights`, and accent or character only in `base_dials`.
- Cap each step: gain change at most `MAX_GAIN_STEP = 0.2`, pace at most `MAX_PACE_STEP = 0.1`, upsell at most `MAX_UPSELL_STEP = 0.2`.
- Clamp to ranges: emotion gains 0 to 1, pace 0.7 to 1.4, upsell 0 to 1, base dials via `cafe.dials.clamp`.
- At most 5 emotions with gain > 0 (keep the highest) and at most 2 base dials.
- At least 1 emotion stays above 0.
- The new `Profile.version` is `current.version + 1`.
- `report` lists everything that was dropped or clamped, and why. It gets stored with the review.

### 2. `cafe/review/propose.py`: `async propose(store, trial_id, mode="rule") -> dict`
- **Build the input** (also stored as `input_summary`): the current profile, today's `TrialSummary`, the last 5 trials
  with their profiles and objectives, the 5 best and 5 worst orders by sat (their utterances with dials, and
  review_text), and walkout and upsell-acceptance rates. Keep it under about 6k tokens.
- `mode="llm"`: one call via `kit.llm.client()`. The system prompt explains the objective, the limits, and the
  allowed dial names (from `cafe.dials`). It must return JSON: `{"changes": {...}, "rationale": "...", "expected_effect": "..."}`.
  Parse it robustly (pull the first JSON object out of the text). On a parse failure, retry once, then
  return `{"changes": {}, "rationale": "parse failure"}`.
- `mode="rule"`: no LLM. A simple hill-climb so the loop can be tested for free. If today beat the previous
  day, keep pushing the same field in the same direction. Otherwise reverse it, or try a different field (emotion gain, pace or upsell), and
  use a step of 0.1. Make it deterministic given the store contents.

### 3. `cafe/review/loop.py`: `async run_day(store, day, personas, menu, rng, mode) -> TrialSummary`
1. `wv_id, profile = store.active_profile()`. Then `start_trial(day, wv_id)`.
2. Draw `orders_per_day` personas from the pool (rng), `simulate_order` each one, then `add_order`. Run at most 2 at a time.
3. `close_trial` -> summary.
4. `propose` -> `validate` -> `add_review(...)`.
5. **Keep the best.** If today's objective is worse than the best valid trial so far by more than `NOISE_MARGIN = 0.02`,
   apply the validated changes to the best trial's profile instead of today's.
6. `add_weight_version(new_profile, review_id)`, then `activate`.

### 4. `cafe/run.py`: CLI
`python -m cafe.run --days 7 --orders 40 --seed 1 --mode rule --db cafe.db [--fresh]`
- `--fresh` deletes the db first. On day 1 it seeds a deliberately mediocre starting profile
  (`emotion_weights={"excited": 0.8}`, `pace=1.3`, `upsell_level=0.9`), so there's room to improve.
- Personas: `make_personas(200, seed)`. Store `hidden_best_profile(personas)` in a small `meta` table or a
  JSON file next to the db, for the check.
- Each day, print a line: `day 3  v3  objective 0.512  sat 0.71  profit $2.10  changed: pace 1.30->1.20, ...`

### 5. `cafe/check.py`: pass/fail
`python -m cafe.check --db cafe.db` prints PASS or FAIL for each criterion, then exits with 0 only if all pass:
1. Every order has a `weight_version_id`, and every version after the first has a `review_id`.
2. The last day's objective is at least `1.10 *` day 1.
3. `profile_distance(last_profile, hidden_best) < profile_distance(first_profile, hidden_best)`.
Also print the objective and distance per day as a small text table.

### 6. `tests/test_review.py`
- Validator: unknown dial dropped, gain step capped, pace clamped, more than 3 fields trimmed, all emotions zeroed is refused, and the version is bumped.
- Rule `propose` is deterministic.
- `run_day` against **fake** Store and simulator objects (in this test file) writes a review and activates exactly one new version.
- Keep-the-best: after a bad day, the next profile is built from the best profile, not the bad one.

## Acceptance check

```
python -m pytest tests/test_review.py -q      -> all pass (fakes only, no network)
```
After A and B merge into `main`, rebase onto it and run the end-to-end check below for seeds 1, 2 and 3.
Paste the per-day table into your PR. If it fails, say which criterion failed. Don't loosen the thresholds to pass.

## Out of scope
Changing Task A's store or Task B's hidden rule. If they make the loop impossible to pass, report it in your PR
and don't patch their files. No voice or UI yet.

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

