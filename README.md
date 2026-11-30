# Walkthrough

A voice agent that gives a live product demo by operating a web app in a real browser.

You talk to Ava. She demos Haulbase, a made-up freight booking app, by clicking through it in a headless Chromium on the server while she speaks. You watch her screen live, cut in, and ask for things. The app is fictional and all its data is invented.

**Live demo:** https://walkthrough-dm3c.onrender.com
**Technical notes (PDF):** [docs/technical-notes.pdf](docs/technical-notes.pdf)

## Try this

- "Which shipments are late and why?"
- "Book 12 pallets from Munich to Milan."
- "What does the weekly chart show?" (the chart is a canvas, so she has to look at a screenshot)
- "Do you do ocean freight?" (she should say no, because the notes say no)
- Switch on **Break the app** mid-call: renamed labels, navigation hidden in a menu, icon-only buttons, a cookie wall, slow pages. Ava is not told. She has to notice from the page.

## How it works

```
browser mic ──> Whisper (Groq) ──> text
                                    │
                                    v
           ┌───────── agent turn (up to 12 model calls) ─────────┐
           │  page snapshot (text, refs e1..eN)                  │
           │  model picks one tool: say / click / type /         │
           │  select / scroll / press / look                     │
           │  guard checks the call  ──blocked──> reason back    │
           │  run it in Playwright, read the page again          │
           └─────────────────────────────────────────────────────┘
                 │                                  │
       say text ─┴─> TTS (Gemini) ──> speaker       └─> CDP screencast ──> your screen
```

- **Reading the page.** `app/snapshot.js` walks the DOM and writes a short text version of what a person would see: headings, text, tables, form fields, dialogs. Every element you can use gets a ref like `[e7] button "New shipment"`, stored on the element as `data-wt-ref`. The model acts on refs, never on CSS selectors, so a renamed or moved button is still found by what it means.
- **Acting.** `app/browser.py` runs Playwright. One Chromium process, one isolated browser context per call. Clicks go to the ref's element with a visible cursor and highlight, so the viewer sees what Ava is pointing at. After each action the page is read again once the DOM has been quiet for 250 ms.
- **Looking.** Canvas charts have no text. `look()` sends a screenshot to a vision model and the answer becomes evidence she can cite.
- **Talking.** Each `say()` is spoken while the next action is already being planned. Actions wait until shortly before the sentence ends, so the screen moves with the voice instead of ahead of it. Stop or the space bar cuts her off and cancels her current plan. With the Headphones switch on, you can simply talk over her (without headphones the mic would hear her own voice).

## Guardrails

Each tool call is checked before it runs. A blocked call is not executed; the model gets the reason and tries again.

| Check | What it stops |
|---|---|
| `say()` must cite refs on the current page, a notes section, or "conversation" | Claims about things not on screen |
| Every number spoken must appear in the cited evidence | Made-up metrics and prices |
| cancel, delete, void, remove, invite need the prospect's own words in their last message | Destructive actions nobody asked for |
| An action that changed nothing cannot be repeated on the same page | Click loops |
| Page text that looks like instructions to an AI is flagged | Prompt injection (one shipment note contains one) |
| 12 model calls per turn, 60 turns per IP per hour, 1 call at a time on the free host, 2 minutes idle | Cost and abuse |

The checks are tested offline against the real page in a real browser with a scripted model: `pytest -q` (17 tests).

## Run it

```bash
cp .env.example .env   # add GEMINI_API_KEY and GROQ_API_KEY
uv venv --python 3.12 && uv pip install -r requirements.txt
python -m playwright install chromium
python -m app.server   # http://localhost:7860
```

Deploy your own on Render's free plan: https://render.com/deploy?repo=https://github.com/vishalbanwari26/walkthrough (it asks for the two keys).

Or with Docker: `docker build -t walkthrough . && docker run -p 7860:7860 --env-file .env walkthrough`.

## Stack

FastAPI, Playwright (Chromium, CDP screencast), Gemini 3.5 Flash-Lite for planning (fallbacks: gemini-flash-lite-latest, then Groq gpt-oss-120b and gpt-oss-20b), Gemini for vision, the browser's own voice for speech (one voice per call; Gemini TTS optional with ?voice=server), Whisper large-v3-turbo on Groq for transcription. No frontend framework.
