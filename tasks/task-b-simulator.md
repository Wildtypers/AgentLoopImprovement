# Task B: Cafe agent and customer simulator

You are one of three agents building the adaptive steering cafe in parallel. **Your job is to generate orders:
synthetic customer personas, a hidden rule for how they react to steering, and a conversation between the cafe
agent and a customer that returns an `OrderResult`.** Task A (types, menu, scoring, store) and Task C (review loop)
are being built at the same time. Code against the contract below. Until Task A lands, stub `load_menu()` and the
dial lists in your own test file.

Work on branch `cafe/b-sim`.

## Your deliverables (all under `cafe/sim/`)

### 1. `personas.py`: `make_personas(n, seed) -> list[Persona]`
Sample from a `random.Random(seed)`, so the same seed gives identical personas. Use the trait ranges from `Persona`
in the contract. `intent` is a list of 1 to 3 menu keys that fits the budget. If `cafe/menu.json` doesn't exist yet,
take the keys from a fixture menu.

### 2. `hidden_rule.py`: how customers *really* react (the review agent never sees this)
- Give each `tone_pref` a hidden ideal profile. Use these as a starting point, and keep them as constants:

  | tone_pref | ideal emotions (gain) | pace | upsell they tolerate |
  | --- | --- | --- | --- |
  | warm | `affectionate` 0.6, `sympathetic` 0.6 | 0.95 | 0.6 |
  | efficient | `confident` 0.7 | 1.15 | 0.3 |
  | playful | `playful_animated` 0.7, `humorous` 0.5 | 1.05 | 0.7 |
  | calm | `serene` 0.6 | 0.85 | 0.4 |

- Mood modifiers. A `rushed` customer adds +0.1 to ideal pace and takes a penalty for any turn over 6.
  A `grumpy` customer dislikes `playful_animated` and `excited` (penalty when used above 0.4).
- `def line_reaction(persona, dials, pace) -> float`: returns a mood change from about -1 to +1 for one cafe line.
  It's based on how closely `dials` and `pace` match the persona's ideal.
- `def accepts_upsell(persona, upsell_level, rng) -> bool`: the probability rises with `upsell_openness` and budget,
  and drops sharply when `upsell_level` is above what the persona tolerates. Pushy upselling also lowers mood.
- `hidden_best_profile(personas) -> Profile`: the single profile that maximises the expected hidden score across
  this mix of personas. A weighted average of the ideals is fine. Round to 2 decimals.
- `profile_distance(a, b) -> float`: Euclidean distance over the union of emotion keys (missing = 0), plus pace
  and upsell_level. Ignore voice and base_dials.

### 3. `cafe_agent.py`
- `cafe_system_prompt(profile, menu) -> str`: the cafe agent's system prompt. It includes the menu with prices,
  says to suggest an add-on according to `upsell_level` (for example 0.5 means "about half of orders"), and
  includes `kit.llm.emotion_rules(...)` restricted to the emotions in `profile.emotion_weights` with gain > 0.
  Write each emotion with its gain, so the LLM tags `[sympathetic 0.6]` and not just `[sympathetic]`.
- In `mode="rule"`, the cafe agent is a small script with no LLM. It greets, takes the intent items, offers one
  add-on with probability `upsell_level`, confirms the total and closes. On each line it picks dials from
  `emotion_weights` (choose an emotion weighted by gain, using that gain) plus `base_dials`.

### 4. `customer.py`
- `mode="rule"`: a scripted customer. They state their intent, accept or decline the upsell via `accepts_upsell`,
  and walk out when mood drops below a threshold or turns exceed `patience`.
- `mode="llm"`: an LLM customer prompted with the persona and its current mood ("you're getting impatient").
  It writes short spoken lines and ends with `[DONE]` or `[LEAVE]`. Mood is still updated by `hidden_rule`,
  never by the LLM. That keeps the ground truth fixed.

### 5. `simulate.py`: `async simulate_order(profile, persona, menu, rng, mode="rule") -> OrderResult`
The loop: cafe line -> mood update from `hidden_rule.line_reaction` -> customer line -> and so on, until done or walkout.
- Record every line as an `Utterance` (cafe lines carry the dials used).
- Build `LineItem`s from the menu and mark add-ons as `was_upsell=True`.
- `rating` = the final mood mapped to 1 to 5, plus a little rng noise. `None` if they walked out.
- `review_text`: one line. A template in rule mode, LLM-written in llm mode.
- **Text only: never call TTS or the steering service.**

### 6. `cafe/sim/__init__.py`
Re-export `make_personas`, `hidden_best_profile`, `profile_distance`, `simulate_order` and `cafe_system_prompt`.

### 7. `tests/test_sim.py`
- Same seed gives identical personas. A different seed gives different ones.
- `simulate_order` in rule mode is deterministic for a fixed rng seed, and always returns a valid `OrderResult`.
- **Signal test (most important):** for 200 personas, the mean rating with `hidden_best_profile(personas)` is
  clearly higher than with a bad profile (for example `emotion_weights={"angry": 0.9}`, `pace=1.4`, `upsell_level=1.0`).
  Assert a gap of at least 1.0 rating point. Without this gap, the review agent has nothing to learn.
- `profile_distance(p, p) == 0`, and it's symmetric.
- A `rushed` persona with patience 4 walks out of a long, slow conversation.

## Acceptance check

```
python -m pytest tests/test_sim.py -q     -> all pass, rule mode, no network
```
Also run one order in llm mode by hand (needs `.env`). Paste the transcript into your PR description.

## Out of scope
Storage, scoring math (use Task A's `order_profit` / `order_sat` only in tests, or stub them), the review agent,
the CLI, voice and UI.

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

