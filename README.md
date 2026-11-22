# Insurance Claim Intake Agent

A local voice-first insurance claim intake app. Faster Whisper transcribes microphone recordings on the local machine; Groq carries on the conversation and returns structured claim facts. The browser speaks Groq's replies with its built-in speech synthesis. Deterministic Python rules continue to handle validation, safety gates, evidence checklists, and routing.

The interface keeps a live camera preview for the claimant, but only photos the claimant explicitly captures are saved as evidence. Images are not analyzed by an AI model. The app prepares a downloadable packet for human review and does not submit claims to an insurer.

## Features

* **Voice or text intake:** browser recordings are transcribed locally; typed turns are also supported.
* **Groq conversation:** answers claimant messages and extracts normalized claim facts.
* **Browser speech:** assistant replies are spoken using the browser's speech synthesis.
* **Manual evidence capture:** preview and explicitly capture photos, optionally labeling their document type.
* **Claim notebook:** extracted facts, missing information, mock policy checks, deterministic routing, and document checklists.
* **PostgreSQL persistence:** stores claim schemas, transcript turns, and evidence metadata. Image bytes and active sessions remain in memory.
* **Packet download:** ZIP containing Markdown notes, an evidence manifest, and captured photos.

## Setup

Python 3.13, PostgreSQL, and a Groq API key are recommended. Python 3.13 is the version used to validate the current faster-whisper dependencies. From this directory in Windows Command Prompt:

```cmd
py -3.13 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

In PowerShell, use `Copy-Item .env.example .env` for the last command instead. Edit `.env` and set your values:

```dotenv
GROQ_API_KEY=your-groq-api-key
GROQ_MODEL=openai/gpt-oss-20b
WHISPER_MODEL=small
DATABASE_URL=postgresql+asyncpg://insurance_app:your-password@localhost:5432/insurance_claims
```

Create the PostgreSQL database and user before starting the app. On startup, it creates relational tables for every Pydantic model in `schemas.py`: `claim_narratives`, `evidence_records`, `safety_facts`, `fact_sources`, `field_validations`, `claim_classifications`, `evidence_rule_findings`, `coverage_evidence_decisions`, `document_checklists`, `document_checklist_items`, `fraud_safety_signals`, `fraud_safety_gates`, and `claim_intake_packets`. It also creates `claim_turn_records` and `claim_evidence_metadata`. Nested schema models use child tables; lists of strings use PostgreSQL text arrays. `DocumentChecklistItem` rows have a context distinguishing checklist items from packet-required documents.

`create_all` creates missing tables but does not migrate or remove tables from an earlier version; any old `claims` or `claim_turns` tables are left untouched. If `DATABASE_URL` is unset, persistence is disabled. Do not commit `.env` or share its contents.

The selected Whisper model is downloaded on first transcription. The default `small` model runs on CPU using int8 computation. Microphone audio is sent to the local backend for transcription; the resulting transcript and claim context are sent to Groq for processing. Claim extraction uses strict JSON Schema output, and conversation uses stateless Chat Completions.

Groq's API has model-specific limits, and its current model documentation lists per-token prices. Check the Groq console for your account's free quota and billing status; free usage is limited and should not be assumed to be unlimited.

## Run

```cmd
python -m uvicorn live_demo.server:app --reload --host 127.0.0.1 --port 4177
```

Open [http://127.0.0.1:4177/](http://127.0.0.1:4177/).

* **Record:** click once to start recording and again to stop and submit it for local transcription.
* **Camera:** open a local preview; use **Capture evidence photo** to submit one still image.
* **Type:** submit a claimant response as text.
* **Adjuster packet:** preview and download the packet.
* **New intake:** clear the current local session.

Camera images are stored only after the user captures them. The selected evidence type and caption are claimant-provided metadata and are not independently verified. Groq never receives image data.

## Mock policies

| Policy | Policyholder | Type | Status |
| --- | --- | --- | --- |
| H0-44721 | Maya Singh | Homeowners | Active |
| AUTO-90210 | Jordan Lee | Auto | Active |
| RNT-3008 | Priya Shah | Renters | Active |
| TRV-7711 | Alex Chen | Travel | Active |
| MED-5520 | Sam Rivera | Medical reimbursement | Active |
| AUTO-11111 | Chris Park | Auto | Lapsed |

Unknown, lapsed, mismatched, and out-of-period policies route to human review. These records are examples, not a carrier connection.

## Architecture

| Component | Responsibility |
| --- | --- |
| `live_demo/server.py` | Local Whisper transcription, session/API lifecycle, manual evidence capture, PostgreSQL persistence, and packet downloads |
| `groq_client.py` | Groq requests for stateless conversation and structured extraction |
| `agent.py` | Groq extraction/classification plus deterministic policy, validation, safety, and packet workflow |
| `policies.py`, `schemas.py` | Intake rules, routing, and structured data |
| `policy_directory.py` | Mock policy records |
| `database.py` | Relational PostgreSQL mappings and persistence |
| `live_demo/app.js` | Recording, browser speech, manual camera capture, and notebook updates |
| `live_demo/index.html`, `live_demo/styles.css` | Responsive interface |

## Tests

Run from this directory. JavaScript tests require Node.js.

```cmd
python -m unittest discover -s tests -p "test_*.py"
node tests/client-regressions.cjs
```

Tests use mocked model responses and devices; they do not call Groq or require a live microphone, camera, or PostgreSQL server.
