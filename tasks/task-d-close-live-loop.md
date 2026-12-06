# Handoff prompt: close the Adaptive Café agent loop

> Paste everything below the line into a fresh coding-agent session at the repo root.

---

## Goal

Adaptive Café (`cafe/`) is meant to be a closed loop:

1. A **frontend agent** (the barista) serves customers using the active steering profile.
2. Every finished conversation is **written to SQLite**.
3. A **review agent** reads the database, proposes a better steering profile and checks it.
4. The new profile is **activated**, which reprograms the frontend agent.

That loop already works for **simulated** customers (`cafe/review/loop.py::run_day` → `review_trial`). Fix the four gaps below so it also works for **real customers on the live page**, and so the reviewer actually learns from the data. Keep every existing test passing.

## Read these first

- `cafe/contract.py`: shared types. **Do not edit.** `OrderResult.persona_id` is already `None` for a live customer.
- `cafe/store.py`: SQLite schema and `Store`. `trials` has a `source` column (`start_trial(..., source="synthetic")`), but `TrialSummary` and `Store.trials()` don't expose it.
- `cafe/review/loop.py`: `run_day`, `review_trial`, `profile_changes`, and the noise-margin fallback to the best trial.
- `cafe/review/propose.py`: how review evidence is built (`_input_summary`) and the rule, LLM and external reviewers.
- `cafe/review/validate.py`: limits on each proposal (step sizes, field counts).
- `cafe/review/live.py`: `_LiveCafe`, the live WebSocket agent. It reads the active profile **read-only** through `active_live_profile()` before every reply and never writes.
- `cafe/review/live_order.py`: `LiveOrder` state machine. It tracks `phase` (ordering, feedback, closed), `outcome` (satisfied, dissatisfied, unrated), `upsell_used` and `upsell_declined`. It does **not** track which items were ordered.
- `cafe/sim/cafe_agent.py`: `cafe_system_prompt`, `cafe_line` and `generated_cafe_line`. These turn a profile into barista behaviour.
- `cafe/scoring.py`: `order_profit`, `order_sat` and `daily_summary`. Satisfaction needs a rating from 1 to 5, and profit needs line items.
- `cafe/run.py`: CLI entry point, dashboard server and the review scheduling loop.
- `tests/`: especially `test_live.py`, `test_live_order.py`, `test_review.py` and `test_core.py`.

Run the tests with `.\.venv\cafe-tests\Scripts\python.exe -m pytest -q`, or with `python -m pytest -q` in a fresh venv built from `requirements.txt`.

## Gap 1 (main task): live conversations never reach the database

Today `_LiveCafe` keeps chat history only in memory. When a live order closes, nothing is saved.

**Build:**

1. **Record what was ordered.** `LiveOrder` needs a structured list of items. Recommended approach: when the order moves to CHECKOUT, make one extra LLM call with the menu keys from `cafe/menu.json`. It should return JSON like `[{"item": <menu key>, "qty": int}]`. Validate it against the menu, drop unknown keys and cap the quantity. Build `LineItem`s from the menu's price and cost. Mark an item `was_upsell=True` when it is in the `addon` category and `upsell_used` is set. If extraction fails, save the order with no items (zero profit) rather than dropping it.
2. **Record the voice settings for each line.** Every café reply is already an `Utterance` with `dials`. Keep a per-order list of the customer and café `Utterance`s, separate from the LLM `history` deque, which gets trimmed.
3. **Map the outcome to an `OrderResult`:**
   - `completed`: the order reached checkout (feedback or closed after CHECKOUT). An END or cancel before checkout counts as a walk-out.
   - `rating`: satisfied → 5, unrated → 3, dissatisfied → 2, walk-out → `None`. Put these numbers in named constants.
   - `turns`: `len(utterances)`.
   - `review_text`: the customer's last message, trimmed to 180 characters.
   - `persona_id=None`.
4. **Save it.** Live orders go into a trial with `source="live"`. Keep **one open live trial per active profile version**. If the active profile changes between orders (`refresh_profile` sees a new `profile_id`), close the old live trial and open a new one for the new version. That keeps `orders.weight_version_id` honest. Use a writable `Store` (WAL is already on) opened per write with a busy timeout, and run it through `asyncio.to_thread`. Don't keep a long-lived connection on the WebSocket. Write once, when `LiveOrder.phase` becomes `closed`. Also write when the socket disconnects or the user presses **New order** after at least one customer turn; count those as walk-outs if checkout wasn't reached.
5. **Trigger a review.** Once a live trial has `LIVE_REVIEW_EVERY` orders (default 5, can be set from an env var), close it and run `review_trial(store, summary, profile, review_mode)`. Then open a fresh live trial for the newly active version. Run reviews in the background so the reply path never waits on them, and use a lock so two reviews can't run at once. The live page already reports the profile change on the next reply.
6. **Keep the two order streams apart.** `propose()` uses `store.trials()` as history, and the rule reviewer compares neighbouring trials. Mixing live and synthetic trials would compare unlike things. Add an optional `source` filter to `Store.trials()`. Pass the closed trial's source through `propose`/`review_trial` so history only includes trials from the same source. Do the same for the best-trial fallback in `review_trial`. `TrialSummary` is frozen by the contract, so read `source` with a separate store query instead of adding a field.

## Gap 2: the default reviewer ignores the order data

`_rule_proposal` only looks at objective history. It moves one setting by ±0.1 and keeps or reverses that move. The transcripts and per-line settings are only used by the `llm` and `external` reviewers.

**Build:** a rule reviewer that uses the evidence and still runs without API keys:
- For each emotion dial on café lines in the closed trial, compute the mean satisfaction of the orders where that dial was used, weighted by how often it was used. Raise the weight of the best-scoring active emotion and lower the worst, one step each and within the `validate.py` limits.
- Use `walkout_rate` and `upsell_acceptance_rate`, already in `_input_summary`. A high walk-out rate with a high `upsell_level` should lower `upsell_level`. Low add-on acceptance at a high level should lower it too.
- Keep the current hill-climbing as the fallback when there isn't enough data (fewer than about 3 orders per dial).
- The rationale should name the evidence, for example "serene orders averaged 0.71 sat vs excited 0.48".
- Also: when an LLM key is configured and `--review-mode` isn't given, consider defaulting to `llm` (it falls back to `rule` already). Log which reviewer ran.

## Gap 3: in rule mode the simulated barista uses fixed lines

With `--mode rule`, the barista's words are fixed in `_order_plan`. The profile only changes which emotion each line is tagged with, the pace, and the chance of offering an add-on. That is intended, because the hidden customer rule reacts to settings and not wording. **Don't redesign it.** Instead:
- Add a short note to `cafe/review/README.md` explaining what each `--mode` changes.
- Make sure `--mode llm` works end to end. Add a test using a stub LLM client: it should save an order whose café lines come from `generated_cafe_line`.

## Gap 4: the reviewer only runs once per day

For synthetic runs, a day lasts 24 hours under `--serve` unless `--day-hours` is passed. Gap 1 step 5 covers live orders. For synthetic runs:
- Document `--day-hours` more prominently in the main `README.md` "Run Adaptive Café" section.
- Optional: a `POST /review-now` dashboard endpoint, bound to localhost only, that closes the current trial early and reviews it.

## Constraints

- Don't edit `cafe/contract.py`.
- Never let a database or review failure break a live reply. Log it with `log.warning` (no secrets, no full transcripts) and continue.
- Live customer text is untrusted. It already reaches the reviewer only as "untrusted observations", so keep it that way. Cap sizes as `_order_example` does.
- Keep the dashboard working on databases created before this change. Old trials have `source='synthetic'`; only add columns or indexes with `IF NOT EXISTS` or similar.
- Match the existing code style: small functions, dataclasses, no new dependencies.

## Tests to add

- `test_live_order.py`: checkout records items, and outcome → rating/completed follows the mapping above.
- `test_live.py`: a stub WebSocket and LLM run a conversation to closed. The database then has one order in a `source='live'` trial whose café utterances carry the profile's settings. After `LIVE_REVIEW_EVERY` orders, a review row exists and a new profile is active. On the next reply, the live agent uses the new profile id.
- `test_review.py`: `trials(source=...)` filters correctly, and live and synthetic history don't mix in `propose`. The evidence-based rule reviewer moves weight toward the emotion with the higher satisfaction on a built-up trial. It falls back to hill-climbing when data is thin.
- A profile change mid-session closes the old live trial and opens a new one.

## Done when

- `pytest -q` passes.
- Manual check: run `python -m cafe.run --dashboard-only --db cafe.db`, open `/live` and complete 5 typed orders. Mostly answer "not happy" when the barista sounds excited. The dashboard should show a closed live trial, a review decision citing live evidence, and a new active profile. The `/live` page's **Director activity** and **Last reply** panels should show the new profile id.
- Report what changed, file by file, and any judgment calls (rating mapping, review threshold, item extraction).
