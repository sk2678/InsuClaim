# InsuClaim — Insurance Claim Live Agent Team

A local, voice-first insurance claim intake system. The claimant speaks or types; local Whisper transcribes audio on the machine; Groq extracts structured claim facts and carries on the conversation; deterministic Python rules apply policy logic, evidence gating, fraud signals, and routing. Everything is persisted to a local PostgreSQL database and viewable on a claims dashboard.

> **Demo only.** This app does not connect to a real insurance carrier, does not confirm coverage, and must not be used for actual claim decisions.

---

## Features

| Feature | Description |
|---------|-------------|
| **Voice intake** | Click and hold the mic button to record; release to transcribe locally via faster-whisper (CPU, no cloud ASR) |
| **Text intake** | Type claimant responses directly into the chatbar |
| **File attachment** | Click the paperclip in the chatbar to attach any image file as evidence |
| **Camera capture** | Open a live camera preview and capture a still frame as evidence; select a document type and add an optional caption |
| **Live notebook** | Extracted claim facts fill in a handwritten-style notebook in real time as the conversation progresses |
| **Claim workflow feed** | Left sidebar shows each step the system takes: LLM extraction, missing fields, routing decisions, safety flags |
| **Document checklist** | "Still needed" panel tracks required documents with checkboxes that tick when evidence is uploaded |
| **Policy lookup** | Checks the claimant's policy number against a synthetic policy directory; flags lapsed, mismatched, or out-of-period policies |
| **Fraud & safety gates** | Deterministic rules fire signals for timing anomalies, vague narratives, high-loss with no evidence, and injury/safety escalation |
| **Routing decisions** | Every intake is routed to one of: `ready_for_adjuster`, `needs_docs`, `special_investigation`, `emergency_escalation`, or `policy_review` |
| **Adjuster packet** | Preview and download a ZIP containing a Markdown handoff packet, evidence manifest JSON, and all captured JPEG photos |
| **Claims dashboard** | Browse all past intakes at `/dashboard`; view the full packet for any claim |
| **PostgreSQL persistence** | Every turn, every extracted field, and every evidence upload is saved across 14 relational tables |

---

## Prerequisites

- **Python 3.13+** (the venv was validated on 3.13; 3.14 works with the PyAV patch below)
- **PostgreSQL** (local instance)
- **Groq API key** — free tier available at [console.groq.com](https://console.groq.com)

---

## Setup

### 1. Create the virtual environment

```cmd
py -3.13 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure environment

```cmd
copy .env.example .env
```

PowerShell: `Copy-Item .env.example .env`

Edit `.env`:

```dotenv
GROQ_API_KEY=your-groq-api-key
GROQ_MODEL=openai/gpt-oss-120b
WHISPER_MODEL=small
DATABASE_URL=postgresql+asyncpg://insurance_app:your-password@localhost:5432/insurance_claims
```

**Available Groq models on the free tier** (as of late 2025):

| Model | Notes |
|-------|-------|
| `openai/gpt-oss-120b` | Recommended — reliable structured JSON output |
| `openai/gpt-oss-20b` | Smaller, less reliable on complex schemas |
| `qwen/qwen3.8-27b` | Alternative |

### 3. Create the PostgreSQL database

```sql
CREATE USER insurance_app WITH PASSWORD 'your-password';
CREATE DATABASE insurance_claims OWNER insurance_app;
```

Tables are created automatically on first server start. No manual migrations needed.

If `DATABASE_URL` is left unset, the app runs without persistence (sessions are memory-only, dashboard shows a warning).

### 4. Python 3.14 — PyAV compatibility fix

If you are using Python 3.14, `faster-whisper` 1.2.1 calls `av.open()` with a `metadata_errors` argument that PyAV 14+ removed. The fix is already applied in `live_demo/server.py` (a one-time monkey-patch at startup). No extra steps needed.

---

## Run

```cmd
python -m uvicorn live_demo.server:app --reload --host 127.0.0.1 --port 4177 --reload-exclude ".venv"
```

> `--reload-exclude ".venv"` prevents spurious server restarts caused by numpy writing cache files inside the venv on import.

Open **[http://127.0.0.1:4177](http://127.0.0.1:4177)**

---

## Using the app

### Intake page (`/`)

1. **Start a session** — the page creates a session automatically on load and resumes it on refresh (30-minute TTL).
2. **Record voice** — hold the mic button, speak as the claimant, release to submit. The transcript appears in the right panel and claim facts fill the notebook.
3. **Type text** — type a claimant response in the chatbar and press Send.
4. **Attach a photo** — click the paperclip icon to select any image file; it is converted to JPEG and uploaded as evidence.
5. **Capture from camera** — click Camera to open a live preview, optionally pick a document type, then click "Capture evidence photo".
6. **View the notebook** — center panel shows extracted facts in handwritten style; a rubber stamp shows the current routing decision.
7. **Download the packet** — click "Adjuster packet" to preview the Markdown handoff notes and download the full ZIP.
8. **New intake** — resets the in-memory session; the previous claim is kept in the database.

### Claims dashboard (`/dashboard`)

Navigate via the "Claims dashboard" button in the header, or go directly to [http://127.0.0.1:4177/dashboard](http://127.0.0.1:4177/dashboard).

- Shows all persisted claims as cards with policyholder name, claim type, severity, routing decision, and timestamps.
- Click **View packet** on any card to read the full Markdown adjuster notes.

---

## Mock policies

| Policy number | Policyholder | Type | Status |
|--------------|-------------|------|--------|
| `H0-44721` | Maya Singh | Homeowners | Active |
| `AUTO-90210` | Jordan Lee | Auto | Active |
| `RNT-3008` | Priya Shah | Renters | Active |
| `TRV-7711` | Alex Chen | Travel | Active |
| `MED-5520` | Sam Rivera | Medical reimbursement | Active |
| `AUTO-11111` | Chris Park | Auto | Lapsed |

Unknown, lapsed, name-mismatched, or out-of-period policies are flagged and routed to `policy_review`. These are synthetic records — not a real carrier connection.

---

## Architecture

```
Browser (Vanilla JS)
    │
    ▼
FastAPI  live_demo/server.py          ← HTTP API + static files, localhost-only
    │
    ├── POST /voice  →  local Whisper (CPU, int8, faster-whisper)
    │
    ├── POST /turn   →  run_claim_workflow()  (agent.py)
    │                       │
    │               ┌───────┴────────┐
    │               │   Groq API     │  2 LLM calls per turn
    │               │  1. ClaimNarrative extraction
    │               │  2. ClaimClassification
    │               └───────┬────────┘
    │                       │
    │               Deterministic rules  (policies.py)
    │               ├── validate_required_claim_fields()
    │               ├── apply_coverage_and_evidence_rules()
    │               ├── generate_document_checklist()
    │               ├── fraud_signal_and_safety_gate()
    │               └── build_claim_intake_packet()
    │                       │
    │               PostgreSQL  (database.py, 14 tables)
    │
    └── GET /dashboard  →  dashboard.html + dashboard.js
```

### Key design principle

The LLM only extracts and classifies. Every routing, fraud, safety, and policy decision is deterministic Python — auditable, testable, and not subject to LLM hallucination.

### Source files

| File | Role |
|------|------|
| `live_demo/server.py` | FastAPI app, all HTTP routes, session management, Whisper transcription, evidence upload |
| `live_demo/index.html` | Intake page — three-column dark-desk UI |
| `live_demo/app.js` | All frontend JS: recording, camera, file attachment, notebook rendering, dashboard nav |
| `live_demo/styles.css` | Dark desk theme, notebook, dashboard card styles |
| `live_demo/dashboard.html` | Claims dashboard page |
| `live_demo/dashboard.js` | Dashboard JS: fetches `/api/claims`, renders cards, packet dialog |
| `groq_client.py` | Async Groq client: `json_object` mode, enum coercion, retry logic |
| `agent.py` | LLM workflow orchestration, system prompts, caching by session revision |
| `schemas.py` | All Pydantic v2 data contracts (11 models) |
| `policies.py` | All deterministic policy, routing, fraud, and safety logic |
| `policy_directory.py` | Synthetic policy lookup |
| `database.py` | SQLAlchemy async ORM, 14 tables, upsert/list/delete functions |

---

## Claim types supported

| Type | Trigger keywords |
|------|-----------------|
| Home water damage | flood, pipe burst, leak, water damage |
| Auto collision | car accident, vehicle, collision |
| Theft / property loss | burglary, robbery, stolen |
| Health / medical reimbursement | hospital, medical bill, treatment |
| Travel delay / cancellation | flight cancelled, travel disruption |
| Other | anything else |

---

## Routing decisions

| Decision | Meaning |
|----------|---------|
| `ready_for_adjuster` | All required fields present, no blockers |
| `needs_docs` | Missing required documents or claim fields |
| `policy_review` | Policy issue (lapsed, name mismatch, unknown number) |
| `special_investigation` | Fraud/timing signals triggered → SIU referral |
| `emergency_escalation` | Injury, safety concern, or habitability issue |

---

## API endpoints

| Method + Path | Description |
|--------------|-------------|
| `GET /api/health` | Model info, Whisper status |
| `POST /api/sessions` | Create a new intake session |
| `GET /api/sessions/{id}` | Resume an existing session |
| `DELETE /api/sessions/{id}` | Discard session (DB record kept) |
| `POST /api/sessions/{id}/turn` | Submit typed claimant text |
| `POST /api/sessions/{id}/voice` | Submit audio blob for Whisper transcription |
| `POST /api/sessions/{id}/evidence` | Upload a JPEG evidence photo |
| `GET /api/sessions/{id}/packet` | Download ZIP: Markdown + evidence JSON + photos |
| `GET /api/claims` | List all persisted claims (dashboard data) |
| `GET /api/claims/{id}/packet` | Get persisted Markdown packet for a session |
| `GET /dashboard` | Claims dashboard page |

All endpoints are restricted to `127.0.0.1` by middleware.

---

## Tests

```cmd
python -m unittest discover -s tests -p "test_*.py"
```

Tests use mocked Groq responses and do not require a live microphone, camera, or PostgreSQL server.

---

## Security notes

- `.env` is gitignored and must never be committed — it contains a live Groq API key.
- All API routes are localhost-only (middleware rejects non-`127.0.0.1` requests).
- Evidence photo bytes are stored in memory only — never written to disk or sent to any external service.
- Groq never receives image data; only transcribed text and structured claim JSON are sent.
- Session ownership is enforced via an HttpOnly cookie with constant-time comparison.
