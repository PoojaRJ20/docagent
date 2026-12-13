---
title: Document Agent
emoji: 📄
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# Autonomous Document Agent

A small autonomous agent that takes a natural-language request, plans its own
task list, executes that plan step by step using an LLM, and produces a
polished Word (`.docx`) document as output — exposed through a single
FastAPI endpoint.

## Architecture

```
POST /agent {"request": "..."}
        │
        ▼
 ┌─────────────┐   1. plan()               ┌──────────────────┐
 │ AutonomousA  │ ───────────────────────▶ │  llm_client.py     │
 │ gent (agent  │ ◀─────────────────────── │  (NVIDIA NIM via   │
 │ .py)         │   JSON: {title, sections} │  OpenAI-compatible │
 │              │                            │  chat.completions) │
 │  2. execute()│   per-section calls        └──────────────────┘
 │  loop over   │ ───────────────────────▶  (same client)
 │  plan steps  │ ◀───────────────────────
 └──────┬───────┘
        │ 3. build_document()
        ▼
 ┌─────────────┐
 │ doc_builder  │  python-docx: title page, headings,
 │ .py          │  bullets, tables, assumptions section
 └──────┬───────┘
        ▼
 outputs/<slug>-<id>.docx  ──▶  GET /download/{filename}
```

- **`app/main.py`** – FastAPI routes (`/`, `/agent`, `/agent/stream`, `/download/{filename}`, `/health`).
- **`app/static/index.html`** – the web UI recruiters use: live plan checklist + document preview + download.
- **`app/guard.py`** – per-IP rate limit, daily cap and concurrency cap so a public link can't drain your API quota.
- **`app/agent.py`** – the agent itself: planning, execution loop, fallback logic.
- **`app/llm_client.py`** – provider-agnostic LLM wrapper (NVIDIA NIM today, one
  config change to swap providers), with retries and a JSON-extraction helper.
- **`app/doc_builder.py`** – turns generated sections into a formatted `.docx`
  with `python-docx` (title page, headings, bullet lists, tables).
- **`app/models.py`** – Pydantic schemas for the API and the internal plan.
- **`app/config.py`** – all environment-driven settings in one place.

## Setup

```bash
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# edit .env and paste your free NVIDIA NIM key from https://build.nvidia.com
```

Run the API:

```bash
uvicorn app.main:app --reload --port 8000
```

Open http://127.0.0.1:8000 for the UI (the API docs are at `/docs`). Settings are read from `.env`
automatically, or export them manually (`NVIDIA_API_KEY`, `NVIDIA_NIM_MODEL`).

Run the tests (offline, no key needed): `pytest -q`

No key yet / demoing offline? Set `USE_MOCK_LLM=1` and the agent runs the
full pipeline against a deterministic local stub instead of a real model —
useful for quickly proving the plumbing works before wiring up billing.

## Deploy it (so recruiters can use it from your portfolio)

The app is one container serving both the UI and the API, so you only host one thing.
Your portfolio just links to its URL.

### Option A: Hugging Face Spaces (free, recommended)
1. Create a free account, then **New Space** → SDK **Docker** → blank template → Public.
2. Push this folder to the Space's git repo (or upload the files in the web UI). The `---` block at the top of this README is what tells Spaces to use Docker on port 7860.
3. In the Space: **Settings → Variables and secrets → New secret** named `NVIDIA_API_KEY` with your key. Do not put the key in any file.
4. Wait for the build. Your link is `https://<your-username>-<space-name>.hf.space`.

### Option B: Render (free web service)
1. Push this folder to a GitHub repo.
2. Render → **New → Blueprint** → select the repo (it reads `render.yaml`).
3. When prompted, paste `NVIDIA_API_KEY`. Your link is `https://document-agent.onrender.com`.
4. Free instances sleep when idle, so the first visit after a quiet period takes about a minute to wake. Mention this next to the link on your portfolio.

### Before you share the link
- Open it and check the badge top-right says **Live model: …**. If it says **Demo mode**, the key was not picked up and the agent is returning canned text.
- Run both example prompts once yourself.
- The guardrails default to 6 runs per visitor per 10 minutes and 300 runs per day in total. Change them with the env vars listed in `.env.example`.
- Generated files are deleted after an hour, so downloads are for the current session.

## Try it (API)

```bash
curl -X POST http://127.0.0.1:8000/agent \
  -H "Content-Type: application/json" \
  -d @test_requests/test1_standard.json

curl -X POST http://127.0.0.1:8000/agent \
  -H "Content-Type: application/json" \
  -d @test_requests/test2_complex.json
```

Each call returns the agent's self-generated plan, an execution log, any
assumptions it had to make, and a `download_url` for the generated `.docx`
(also saved under `outputs/`).

### Test case 1 — standard request
`test_requests/test1_standard.json`: a fully-specified business proposal
request (client, services, deliverables all named). The agent plans a
standard proposal structure — Executive Summary, Scope of Work, Timeline
(table), Investment (table), Next Steps — and fills it in directly.

### Test case 2 — ambiguous / complex request
`test_requests/test2_complex.json`: a vague, under-specified, mildly
self-contradictory ask ("budget is tight but leadership wants it done
properly," no team named, "just put something together"). The agent has to
decide the document type and structure itself, and is expected to surface
the gaps as explicit **assumptions** — both in the JSON response and as a
visible "Assumptions Made by the Agent" section at the top of the generated
document — rather than silently inventing facts.

## Engineering improvement: Multi-step planning

**What was implemented:** the agent does not use a hardcoded document
template. Given the request, it first asks the LLM to produce a structured
plan — a JSON TODO list of sections, each with a title, a format
(`paragraph` / `bullets` / `table`), and instructions — plus any assumptions
required to proceed. It then executes that plan section by section, passing
a running summary of already-written sections into later steps so the
document stays internally consistent (e.g. the Timeline section is aware of
what the Scope section already committed to).

**Why this one:** of the eight options, this is the one that most directly
demonstrates *autonomy* rather than a fixed pipeline — the agent is deciding
its own steps and their shape based on the request, which is exactly what
the assignment is testing. It also naturally produces the artifact the
grading rubric explicitly asks to see ("the agent-generated task list").

**How it improves the agent:**
- The same code path handles a business proposal, a project plan, meeting
  minutes, etc. — the structure comes from the plan, not from `if/else`
  branches per document type.
- Choosing section *format* (table vs. bullets vs. prose) as part of the
  plan means structured data (pricing, timelines) renders as an actual
  table instead of an LLM trying to fake one in prose.
- Because planning is a separate, inspectable step, its output is visible in
  the API response — you can see *why* the document looks the way it does,
  which is useful both for debugging and for the ambiguous test case (the
  assumptions list makes the agent's reasoning legible instead of hidden
  inside a single opaque generation call).

A malformed/failed planning call falls back to a built-in default plan
(see `DEFAULT_PLAN` in `agent.py`) rather than failing the whole request —
a small deliberate touch of resilience layered on top of the planning
feature itself.

## Debugging insight (for the video)

While testing end-to-end locally in a mock/offline mode (`USE_MOCK_LLM=1`,
a stub that returns canned JSON instead of calling a real model), every run
was silently falling back to the generic `DEFAULT_PLAN` instead of using the
mock planner output — even though the mock function clearly had a branch for
it. The execution log surfaced the actual cause immediately: `JSONDecodeError:
Expecting value: line 1 column 2 (char 1)`, meaning the planner call wasn't
returning the JSON branch of the mock at all.

Root cause: the mock's routing logic pattern-matched on a substring of the
*planner's* system prompt to decide which canned response to return, but the
substring it checked for (`"respond only with a json array"`) didn't
actually match the real prompt text (`"Respond ONLY with a JSON object"` —
object, not array, and different wording besides). So the mock silently fell
through to its generic text-response branch, which came back as a plain
sentence — not JSON — and `extract_json()` correctly rejected it, triggering
the (correctly-implemented) fallback path.

The fix was to match on a stable substring that actually appears in the real
prompt (`"planning module"`) and to make the mock's return shape match the
*real* schema exactly (a JSON object with `document_type`/`title`/
`sections`, not an ad hoc array) so the mock and the real API path are
interchangeable in every caller. The bug was caught precisely because the
fallback-and-log design (built for the "engineering improvement" itself)
made the failure visible in the API response instead of silently producing
a wrong-but-plausible-looking document — a good example of why the
fallback/logging was worth building even before it caught anything "real."

## Tradeoff discussion (for the video)

**Autonomous planning vs. deterministic workflows.** A hardcoded pipeline
per document type (fixed sections, fixed order) would be more predictable,
easier to unit test exhaustively, and cheaper (no planning LLM call). Letting
the agent generate its own plan makes it generalize to document types and
requests I didn't anticipate, and is what actually demonstrates "autonomy"
per the assignment brief — but it trades away some predictability: a
malformed or oddly-shaped plan is possible, which is why `_validate_plan()`
and the `DEFAULT_PLAN` fallback exist. In a production system I'd land
between the two: keep autonomous planning for section *selection*, but
constrain the plan schema more tightly (e.g. an enum of allowed section
types per document category) so the agent still has freedom to decide
structure without full free-form JSON in the loop.

## API reference

| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Web UI. |
| `POST` | `/agent/stream` | Same run as `/agent`, streamed as newline-delimited JSON events (`plan_ready`, `section_start`, `section_done`, `done`, `error`). Used by the UI. |
| `POST` | `/agent` | Run the agent on `{"request": "..."}`; returns plan, execution log, assumptions, and a download URL. |
| `GET` | `/download/{filename}` | Download a previously generated `.docx`. |
| `GET` | `/health` | Liveness + which LLM mode is active. |

## Changes in v1.1 (deployment pass)

- **Fixed a crash on fresh installs.** `openai==1.51.0` is incompatible with current `httpx`, so the client failed to construct (`unexpected keyword argument 'proxies'`). With a real key, every call failed and the fallbacks hid it behind placeholder text. `requirements.txt` now allows `openai>=1.55.3,<2`.
- `.env` is now actually loaded (`python-dotenv` was listed but never called).
- LLM client retries on 429 and 5xx, and retries without `response_format` if a model rejects it.
- Plan section ids are renumbered 1..n and capped at 8; the shared `DEFAULT_PLAN` is deep-copied so it can't be mutated.
- Download filenames are validated against a strict pattern; request length is capped.
- Added the UI, streaming endpoint, guardrails, Dockerfile, `render.yaml` and a test suite.
