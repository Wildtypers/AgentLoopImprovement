# Adaptive Cafe review loop

The runner records each synthetic order in SQLite as it finishes. At the end of each trial it reviews the results, records the decision and its validation, and activates a steering profile for the next day. The dashboard reads those same rows every few seconds and shows the trial, orders, profile versions, and review decisions.

## Run and watch

From the repository root, install `requirements.txt` in a Python 3.12 or 3.13 environment. The simulation requires Task A's store, menu, and dials and Task B's simulator.

```powershell
python -m cafe.run --days 1 --orders 40 --mode rule --db cafe.db --serve
```

Open [the local dashboard](http://127.0.0.1:7862). The `--serve` run spreads orders across 24 hours by default and schedules the review at the end of that window. Add `--day-hours 0.02 --orders 12` to watch a roughly 72-second trial. The dashboard stays available after the run until you stop the process.

### What `--mode` changes

`--mode` picks who writes the simulated conversation. The hidden customer rule scores the steering settings either way, not the wording.

- `--mode rule` (default) needs no API key. The barista's words are fixed lines from the simulator's order plan. The active profile chooses the emotion dial on each café line, the pace, and the chance of an add-on offer.
- `--mode llm` sends each café line to the configured LLM with the profile's system prompt (`cafe_system_prompt`), and the model rewords it. `generated_cafe_line` keeps the model's emotion tag only when the profile enables it, at the profile's gain. Customer lines and reviews are reworded too. The order facts, turn sequence and scoring stay the same.

`--review-mode` is separate: `rule`, `llm` or `external`. Leave it out and the runner uses `llm` when a Groq, Gemini or OpenAI key is configured, and `--mode` otherwise. The LLM reviewer falls back to the rule reviewer if the model fails. The log names the reviewer that ran.

The rule reviewer always takes one hill-climbing step: it repeats the last change if the objective improved and tries a different setting otherwise. When the closed trial has enough evidence, it also does the following:

- **Emotion evidence.** When at least two active emotions each have 3 or more orders, it raises the emotion with the higher mean order satisfaction and lowers the lower one. When only one emotion is active and its orders average below the 0.6 satisfaction floor, it lowers that emotion and starts a calmer one.
- **Upsell evidence.** A high walk-out rate, or low add-on acceptance, at a high `upsell_level` lowers the upsell level.

The rationale quotes the numbers, for example `serene orders averaged 0.71 sat vs excited 0.48`.

To resume an interrupted trial, rerun the command with the same database and seed. Leave out `--fresh` to keep the recorded orders and their schedule. To inspect a database without simulating new orders, run `python -m cafe.run --db cafe.db --dashboard-only`.

## Talk to the live café agent

Type an order or enable the microphone on the [live café page](http://127.0.0.1:7862/live). The configured LLM responds to your actual messages. With `DEEPGRAM_API_KEY` configured, Deepgram transcribes microphone input and voices replies.

The agent reads the active steering profile from the selected SQLite database before each reply. The page shows the profile it is using. Each live conversation keeps its own chat history for the current session. When the direct model key is missing or rejected, the live page uses Deepgram's managed Gemini model if a Deepgram key is configured and shows that source in the model label.

Say **That's all** when you finish ordering. The café confirms the order and checks whether you are happy with it. Give feedback or explain a correction. When the conversation ends, the page shows the customer's outcome and turns off the microphone. Choose **New order** to start over.

With a database that has an active profile, every live conversation is saved when it ends. The order is saved when the café says goodbye, when you choose **New order**, or when you close the page after at least one message. A conversation that never reached checkout counts as a walk-out. Satisfied, unrated and dissatisfied answers become ratings of 5, 3 and 2. After checkout, the café makes one extra LLM call to list the ordered menu items, which sets the order's profit. Live orders go into a `source = 'live'` trial for the active profile version. That trial is closed when the active version changes. When it reaches `LIVE_REVIEW_EVERY` orders (default 5), it is closed and reviewed in the background, and the resulting profile becomes active. The review only compares live trials with earlier live trials, never with synthetic days.

**Director activity** links the active profile to the trial and review that produced it. It shows the reviewer source, rationale, and settings that changed. **Last reply** shows the profile and steering settings used by the live agent. A profile saved by the director takes effect on the café's next reply.

## Try the Deepgram Café Demo

Open **Deepgram Café Demo** in the dashboard header. The architecture diagram shows the café subagent handling customer orders and the director using customer outcomes to select a steering profile for it. In **Café Counter**, choose a customer and a drink, then click **Run simulation**. The demo scores a baseline and tries increases and decreases in speaking pace, upsell rate, and emotion gain. It also tests shifts toward serene and playful tones. Every trial uses the same six orders and random seeds. Each round starts from the best profile so far. The demo tries smaller adjustments when the initial steps stop improving the score and stops when those yield no improvement or it reaches ten rounds.

The **Director’s decision** panel shows the initial recommendation, the settings the director selected, and the measured customer outcomes. The two conversation panels show the subagent serving the same customer with the baseline and selected profiles. The trial table shows every test. The demo selects the highest-scoring trial that meets the 60% mean satisfaction floor. If every trial falls below the floor, it selects the highest score overall. Each demo runs in its own in-memory SQLite database and uses the same simulator, scoring, and profile validation as the daily runner.

The default uses scripted dialogue. With `DEEPGRAM_API_KEY` configured, choose **Deepgram voices** under **Playback** to hear the two displayed conversations. The steering gateway applies the barista's pace and dials when configured. Plain Flux audio uses the profile's pace during browser playback.

With a Groq, Gemini, or OpenAI key configured, **AI-generated dialogue** rephrases the two displayed conversations and preserves the order facts, turn sequence, and steering dials. If the model is unavailable or rate-limited, the demo continues with scripted dialogue. Choose **External agent** under **Reviewer** when `CAFE_REVIEW_AGENT_URL` is configured to include that reviewer's suggestion in the search.

## Use an external reviewer

Set `CAFE_REVIEW_AGENT_URL` in `.env` to the external agent's HTTP(S) endpoint. Set `CAFE_REVIEW_AGENT_TOKEN` if it requires a Bearer token. Run the simulation with `--review-mode external`. This keeps the customer simulator in rule mode and consults the external agent once when the day closes.

```powershell
python -m cafe.run --days 1 --orders 12 --mode rule --review-mode external --day-hours 0.02 --db cafe.db --serve
```

The runner sends a JSON `POST` with `task`, `instructions`, and `input_summary`. The summary includes trial metrics, profiles, per-emotion `dial_evidence`, and the best and worst order examples from the same source (live or synthetic). Live customer text is passed as untrusted observations, with size caps. The endpoint can return a proposal directly or put it under a `proposal` key.

```json
{
  "changes": {"pace": 1.2, "emotion_weights": {"excited": 0.7}},
  "rationale": "Customers who waited through longer turns gave lower ratings.",
  "expected_effect": "Improve satisfaction by shortening interactions."
}
```

The runner validates the response before applying it. If the endpoint is unavailable or gives an invalid proposal, external review mode uses the local rule reviewer and records the fallback with the decision. Use `--review-mode llm` to use the repo's configured LLM provider as a reviewer. When an external endpoint is also configured, LLM review mode tries that endpoint first.

## Check the experiment

Run a seven-day experiment without wall-clock pacing, then check the SQLite file. Use a separate database for each seed or use `--fresh` to reset the selected file.

```powershell
python -m cafe.run --days 7 --orders 40 --seed 1 --mode rule --db cafe.db --fresh
python -m cafe.check --db cafe.db
python -m pytest tests/test_review.py -q
```
