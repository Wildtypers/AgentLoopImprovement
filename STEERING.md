# Steering: directing a voice like an actor

Normal text-to-speech reads the words. **Steering** also lets you say *how*: angry, whispering,
sarcastic, with a Scottish accent, as a cowboy. You do it with **dials**. Each dial is a voice
quality with a **gain**: in the starters' tags it runs from 0.3 (a hint) to 1.0 (all the way). You
can mix a few.

> **Pointing a coding agent at this repo?** Send it to
> [section 9](#9-full-reference-the-exact-rules). It lists every voice and dial, the ranges, the
> markup grammar, the limits and the rules a client must follow.

Your organisers run a shared steering service for the event. You need two things from it:

- a **base URL** (`STEER_URL`)
- a **token** (`STEER_TOKEN`), which is your personal key to it

**Get both here: <https://intern-steer.deepgram.com/claim>.** Type your name and the event password (an organiser tells you it).
The page shows your token **once**, with both lines ready to paste. If you lose it, claim a new
one and tell an organiser so they can switch the old one off.

This page shows how to use them, from the starters, from the command line and from your own code.

## 1. Set it up

Paste the two lines from the token page into `.env`:

```bash
STEER_URL=https://...        # exactly as the page shows it
STEER_TOKEN=your-token-here
```

Keep the token private: don't commit it or paste it in chat. `.env` is already git-ignored.

Start a starter (`python voice_agent.py` or `python agent_to_agent.py`). The terminal, and the
pill at the top right of the page, tell you what happened:

- **Steering ON**: the agents' emotions change how they sound.
- **Steering OFF (<reason>)**: the agents use plain Flux TTS and the dials do nothing (the page
  still shows the emotions they picked). The reason is something like "bad token", "can't reach
  the service" or "switched off". Fix `.env` and restart.

For the examples below, load your `.env` into the shell:

```bash
set -a; source .env; set +a      # now $STEER_URL and $STEER_TOKEN exist
```

## 2. The HTTP API

Every route needs the header `Authorization: Bearer $STEER_TOKEN`.

| Route | What it does |
| --- | --- |
| `GET /healthz` | Is it up? Returns 200. |
| `GET /voices` | Which voices steering supports. |
| `GET /dials` | The dials: name, group, usable range and a suggested gain. |
| `POST /speak` | Speak a line with dials. Streams audio back. |

### Is it up?

```bash
curl -i -H "Authorization: Bearer $STEER_TOKEN" "$STEER_URL/healthz"
```

### Which voices?

```bash
curl -s -H "Authorization: Bearer $STEER_TOKEN" "$STEER_URL/voices"
# {"voices": ["flux-kit-en", ...]}
```

### Which dials?

```bash
curl -s -H "Authorization: Bearer $STEER_TOKEN" "$STEER_URL/dials"
# {"dials": [{"name": "angry", "group": "emotion", "min": 0.3, "max": 1.0, "suggested": 0.7}, ...]}
```

The groups are `emotion`, `accent` and `character`.

### Speak

`POST /speak` takes JSON:

| Field | Meaning |
| --- | --- |
| `voice` | A name from `/voices`. |
| `text` | What to say. Plain text (`[[markup]]` works too, see [section 9](#inline-markup-in-the-raw-api)). |
| `dials` | An object like `{"angry": 0.8}`. Use `{}` for none. Each dial has its own `min` and `max` in `/dials` (a few go below 0.3 or above 1.0); anything outside is clamped. |
| `pace` | Speed, 1.0 is normal. Optional. |
| `context_id` | Optional. See [chaining](#4-chaining-sentences-with-context_id). |

The answer is **raw audio**: 16-bit PCM, 24,000 Hz, mono, no header, sent in chunks as it's made.
The `x-context-id` response header is the id to pass on your next call.

Save it and play it. Raw PCM has no header, so tell your player what it is, or wrap it in a WAV:

```bash
curl -s -X POST "$STEER_URL/speak" \
  -H "Authorization: Bearer $STEER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"voice": "flux-kit-en", "text": "I cannot believe you did that.", "dials": {"angry": 0.8}}' \
  -o out.pcm

# Wrap it as a WAV, then play it (use whichever you have):
ffmpeg -f s16le -ar 24000 -ac 1 -i out.pcm out.wav     # or: sox -t raw -r 24000 -e signed -b 16 -c 1 out.pcm out.wav
afplay out.wav                    # macOS
# or play it straight from the raw file:
ffplay -f s16le -ar 24000 -ac 1 -autoexit out.pcm
```

To see the context id, add `-D -` (print the headers) to the curl:

```bash
curl -s -D - -o out.pcm -X POST "$STEER_URL/speak" ... | grep -i x-context-id
```

### Errors

Errors come back as JSON, `{"error": "..."}`, with one of these codes:

| Code | Meaning | What to do |
| --- | --- | --- |
| 400 | A dial or voice name isn't valid, the text isn't 1 to 600 characters, or the body is malformed. | Check names against `/dials` and `/voices`, and keep `text` short. The message says which one. |
| 401 | Missing or wrong token. | Check `STEER_TOKEN` in `.env`. |
| 429 | You're going too fast (rate limited). | Wait a few seconds and retry slower. |
| 502 | The service hiccuped. | Retry once. |
| 503 | The service is busy or paused. | Wait a moment and retry. If it stays 503, remove `STEER_URL` from `.env` to use plain Flux TTS, and tell an organiser. |

The starters' client (`kit/tts.py`) already retries a 429 or 503 up to three times, after 0.5 s,
1.5 s and 4 s. If the service is still saying no, that one sentence is skipped (the page says why) and
the agent carries on.

## 3. A tiny standalone Python example

This saves one steered line to a WAV file. It only needs `aiohttp` (already installed with this
project). Save it as `steer_demo.py` and run it with `uv run steer_demo.py`.

```python
import asyncio
import os
import wave

import aiohttp
from dotenv import load_dotenv

load_dotenv()
URL = os.environ["STEER_URL"].rstrip("/")
HEADERS = {"Authorization": f"Bearer {os.environ['STEER_TOKEN']}"}


async def speak(session, text, dials, voice="flux-kit-en", context_id=None):
    body = {"voice": voice, "text": text, "dials": dials, "context_id": context_id}
    async with session.post(f"{URL}/speak", json=body, headers=HEADERS) as resp:
        if resp.status != 200:
            raise RuntimeError(f"{resp.status}: {await resp.text()}")
        pcm = bytearray()
        async for chunk in resp.content.iter_chunked(4096):  # audio arrives as it's made
            pcm.extend(chunk)
        return bytes(pcm), resp.headers.get("x-context-id")


async def main():
    async with aiohttp.ClientSession() as session:
        pcm, ctx = await speak(session, "I cannot believe you did that.", {"angry": 0.8})
        pcm2, _ = await speak(session, "Not one word. Not one.", {"angry": 0.8}, context_id=ctx)
    with wave.open("out.wav", "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)       # 16-bit
        w.setframerate(24000)
        w.writeframes(pcm + pcm2)
    print("wrote out.wav")


asyncio.run(main())
```

Then `afplay out.wav` (macOS) or `ffplay out.wav`.

## 4. Chaining sentences with `context_id`

A long speech is spoken one sentence at a time. If each sentence were a fresh call, the voice
could drift a little between them. So the first call returns an `x-context-id` header, and you
send it back as `context_id` on the next call. The voice then carries over. `kit/tts.py` does this
for you, one chain per voice; the Python example above does it by hand (`ctx`).

Start a new chain (`context_id: null`) for a new line from a new character.

## 5. Dials in the starters: emotion tags

The agents direct themselves. The LLM is told to start every sentence with an emotion tag:

```
[excited] Oh, I love that idea! [skeptical 0.6] But will it actually work?
```

`kit/llm.py` cuts the reply into sentences as it streams in, reads each sentence's tag and sends
that sentence to `/speak` with the tag as its `dials`. The tag is never spoken.

| Tag | Does |
| --- | --- |
| `[sad]` | The `sad` dial at 0.8. |
| `[sarcastic 0.6]` | The `sarcastic` dial at 0.6 (kept between 0.3 and 1.0). |
| no tag | The sentence keeps the previous sentence's emotion. |
| `[made_up]` | Unknown names are dropped. |

The LLM may only pick **emotion** dials (the list comes from `GET /dials` at startup). Accents
and characters are a fixed part of who an agent is, so you set those yourself: `BASE_DIALS` in
`voice_agent.py`, or `base_dials` on each `Agent` in `agent_to_agent.py`. They sit under every
sentence:

```python
BASE_DIALS = {"accent_ireland": 0.7}        # every sentence: {"accent_ireland": 0.7, "excited": 0.8}
```

Want pauses or pace changes too? The raw API's `[[pause=0.5]]` and `[[pace=1.2]]` markup
([section 9](#inline-markup-in-the-raw-api)) works inside the text you send, so you can teach the LLM to write it.

## 6. Tips

- **One or two dials at a time.** Piling on five makes mush.
- **Gains of 0.5 to 0.9 sound best.** At 0.3 it's barely there; at 1.0 it can get silly (which is
  sometimes the point).
- **Some dials change speed or volume**: `whisper` is quiet, `out_of_breath` is fast, and
  `deep_authoritative` is slow. That's part of the effect.
- **Short sentences work best.** Long ones can lose the effect halfway through.
- **Buffer before you play.** The first audio usually arrives in about half a second (up to about
  1 s when it's busy). With up to about 16 lines being made at once, audio comes faster than it
  plays; with more than that it can fall a little behind. If you play audio yourself, collect
  about 0.75 s of it (36,000 bytes) before you start, or the whole sentence if it's shorter, or the
  voice can stutter. `kit/tts.py` does exactly this, and keeps making the next sentence while
  the current one plays.
- **Try it first.** Type a line to the voice agent (the keyboard button), or use the curl and
  Python examples above.

## 7. Limits and good manners

The steering service is **shared** by everyone at the event, so:

- Each token gets **90 requests a minute** and **2 at a time**. Past that you get a 429: slow down.
  (The starters make one request at a time, one sentence each, which stays well under the rate.
  Two starters running at once on the same token share the 2 slots, so run one at a time.)
- **One browser tab at a time.** A starter runs one session; opening a second tab takes over from
  the first.
- One `/speak` takes at most **600 characters**. Split longer text into sentences.
- Dial gains are **clamped server-side** to each dial's `min`..`max`, so 5.0 just means `max`.
- **Be gentle in loops.** If you call `/speak` from a script, add a short `await asyncio.sleep`
  between calls, and don't run loops while you're waiting for an idea.
- Don't share your token, and don't run more scenes than you need at once.
- Text you send may be logged by the organisers, so don't send anything private.
- The service can be switched off at any time. That's normal: restart and the starters fall back to plain voices.

## 8. Falling back to plain Flux TTS

Steering is optional. Without it (no `STEER_URL`/`STEER_TOKEN`, a bad token or the service down)
the starters use plain Flux TTS with your `DEEPGRAM_API_KEY`. Everything still works. The voices
are normal and the dials are ignored, but the LLM still tags its sentences, so the page still
shows each emotion.

If you want steering back after a problem, fix the cause (check `STEER_URL` and `STEER_TOKEN`)
and restart.

## 9. Full reference: the exact rules

This is the whole contract, in one place, for you or a coding agent. If something here and
`GET /dials` or `GET /voices` disagree, the service wins.

### What exists

**Only the 60 dials below, plus `pace`, exist.** The service has no other controls you can use:
no pitch, age, or overall "expressiveness" knob. Don't invent names. A dial name the service
doesn't know is an error in the `dials` field and is silently skipped in inline markup.

**Voices (50).** Each is `flux-<name>-en`, for example `flux-kit-en`:
alexis, bree, brittany, brooke, bruce, clark, cliff, cole, colin, conor, deepa, donovan, drew,
elise, gemma, hal, haley, hannah, harriet, heather, hendrik, jack, kai, kelsey, kit, krista, luke,
maeve, marcelo, marcus, meena, meghan, miles, naveen, nora, paige, priya, renee, robbie, robyn,
rufus, russ, sean, sharon, sienna, steve, tanner, tara, wade, wes.

**Emotion (30).** The suggested gain is 1.0 for all of them. A negative gain pushes the
quality the other way; that is untested, so stay at 0 or above.

| Range | Dials |
| --- | --- |
| up to 1.0 | `affectionate`, `aggressive`, `amazed`, `angry`, `apologetic`, `confident`, `curious`, `elated`, `enthusiastic`, `enunciate`, `excited`, `flirtatious`, `frustrated`, `humorous`, `joyful`, `panicked`, `playful_animated`, `playful_chill`, `sad`, `sarcastic`, `serene`, `skeptical`, `sympathetic`, `terrified`, `tired`, `whisper`, `angry_wow` |
| up to 1.25 | `whisper_wow` |
| up to 1.5 | `serene_wow` |
| up to 4.0 | `laugh_wow` |

**Accent (13).** Range 0 to 1.0, suggested 1.0: `accent_australia`, `accent_england`,
`accent_hongkong`, `accent_india`, `accent_ireland`, `accent_malaysia`, `accent_newzealand`,
`accent_philippines`, `accent_scotland`, `accent_singapore`, `accent_southafrica`,
`accent_wales`, `accent_westindies`.

**Character (17).** The JSON calls this group `character`.

| Range | Suggested | Dials |
| --- | --- | --- |
| 0 to 1.0 | 1.0 | `chipmunks`, `deep_authoritative`, `dr_evil`, `dr_strangelove`, `horse_announcer`, `nervous`, `old_timey_radio`, `plugged_nose` |
| 0 to 1.5 | 1.0 | `cowboy`, `golf_announcer`, `stadium_announcer` |
| 0 to 2.0 | 1.0 | `auctioneer`, `drunk_cowboy`, `out_of_breath` |
| 0 to 3.0 | 1.0 | `drunk` |
| 0 to 0.5 | 0.5 | `phone`, `underwater` |

**Pace.** 0.7 (slower) to 1.4 (faster), 1.0 is normal.

### Gains

- Out-of-range gains are **clamped** to the dial's range, never rejected. A gain that isn't a
  finite number is a 400.
- Start at 0.5 to 1.0. Go above 1.0 only on dials whose range allows it (the `_wow` dials,
  `drunk`, `auctioneer`, the announcers...).
- Stack at most two or three dials. Strong stacks can sound strained.
- **The starters are stricter than the API.** Their emotion tags (section 5, `kit/llm.py`) keep
  gains between 0.3 and 1.0 and use 0.8 for a bare name. The raw API allows each dial's full range
  and uses its suggested gain for a bare name.

### `POST /speak`

Body: `{"voice": "...", "text": "...", "dials": {"name": gain}, "pace": 1.0, "context_id": "..."}`.
Only `voice` and `text` are required.

- `text` is 1 to 600 characters, **counting any `[[tags]]`**. Text that is only tags is a 400.
- `dials` apply to the whole request. An unknown name here is a 400.
- `pace` is the starting tempo.
- The response is raw PCM: 16-bit little-endian, mono, 24,000 Hz, streamed in chunks. Headers:
  `x-sample-rate: 24000` and `x-context-id`.

### Inline markup in the raw API

`/speak` also understands `[[...]]` inside `text`. (The starters don't use it: their single-bracket
tags in section 5 become the `dials` field instead. You can still send this markup yourself.)

- `[[name]]` or `[[name=gain]]` sets a dial. Separate several with commas:
  `[[sad=0.6, accent_ireland=0.4]]`. Names are case-insensitive.
- A later tag with dials **replaces** the previous inline dials; it doesn't add to them. The
  body's `dials` still apply underneath, and an inline dial with the same name overrides it.
- `[[pause=S]]` is S seconds of silence (0.2 to 2). Several pauses in a row add up.
- `[[pace=X]]` sets the tempo (0.7 to 1.4) until the next pace or reset.
- `[[neutral]]` (or `[[reset]]` or `[[none]]`) clears the inline dials and puts pace back to 1.0.
- One tag can mix them: `[[angry=0.8, pace=1.2, pause=0.5]]`.
- Unknown names and bad values inside tags are dropped silently and never spoken.
- Single brackets are spoken as text: `[laughs]` is read out.
- Each tag starts a new segment. A segment under 12 characters (like "Sorry.") joins a
  neighbour and takes that neighbour's dials. It never joins across a pause.

### `context_id`

- Send the last `x-context-id` back as `context_id` on the next call **with the same voice**,
  and the voice carries over.
- An id lasts 30 minutes after its last use. An unknown or expired id quietly starts a fresh
  context, with no error.
- Use a new chain for each character.

### Limits

| Limit | Value | Past it |
| --- | --- | --- |
| Requests per token | 90 a minute | 429 |
| At once per token | 2 | 429 |
| Text per request | 600 characters, tags included | 400 |
| Whole service | 64 at once; a request waits up to 20 s for a free slot | 503 "busy" |
| Paused by organisers | every route | 503 "paused: ..." |

### How it sounds

- **Loudness is evened out.** Strong dials make the raw voice quieter, so the service brings
  them back up to the plain voice's level. Soft dials stay softer on purpose: `whisper` and
  `whisper_wow` most, then `sad`, `tired`, `serene` and `serene_wow`. The first fraction of a
  second of a new voice-and-dials mix can settle slightly.
- **Pace** above 1.0 speeds the voice up; below 1.0 slows it down without changing pitch.
  `auctioneer`, `out_of_breath` and `drunk` may change the speed by themselves.
- **Very short text** gets trimmed of the silence the voice adds. One-word lines work, but a
  short exclamation is better joined to its neighbour than tagged on its own.

### Rules for a client

The starters (`kit/tts.py`) follow rules 1 to 3 and 5; a sentence never gets near 600 characters,
so they simply cut at 600 instead of rule 4. Follow them all if you write your own client.

1. Send **one sentence per request**, one request at a time per voice, and chain them with
   `context_id`.
2. **Buffer before playing**: about 0.75 s of audio (36,000 bytes), or the whole response if it's
   shorter. Then keep playing as chunks arrive.
3. On **429 or 503**, wait and retry: 0.5 s, then 1.5 s, then 4 s. On 502, retry once. On 400,
   fix the request; don't retry it. (`kit/tts.py` retries 429 and 503 this way.)
4. **Split text over 600 characters** at sentence ends, and chain the pieces.
5. Use only names from `GET /dials` and `GET /voices`. Fetch them at startup rather than
   hard-coding them, in case the list changes.
6. Never put the token in code, logs or commits: read `STEER_TOKEN` from `.env`.

