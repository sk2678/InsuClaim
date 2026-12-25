"""Local Whisper transcription and Groq-backed insurance claim intake API."""

from __future__ import annotations

# faster-whisper 1.2.1 calls av.open(..., metadata_errors="ignore") but
# PyAV 14+ removed that parameter. Strip it before PyAV sees it.
import av as _av
_real_av_open = _av.open
def _patched_av_open(*args, **kwargs):
    kwargs.pop("metadata_errors", None)
    return _real_av_open(*args, **kwargs)
_av.open = _patched_av_open

import asyncio
import base64
from contextlib import asynccontextmanager
import io
import json
import logging
import os
import secrets
import sys
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from av.error import FFmpegError

APP_DIR = Path(__file__).resolve().parents[1]
DEMO_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _load_dotenv() -> None:
    env_path = APP_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _cors_origins() -> list[str]:
    raw = os.getenv("FNOL_CORS_ORIGINS", "")
    if raw.strip():
        return [origin.strip() for origin in raw.split(",") if origin.strip()]
    return ["http://127.0.0.1:4177", "http://localhost:4177"]


_load_dotenv()

from agent import MODEL, blank_claim, build_initial_workflow_state, run_claim_workflow  # noqa: E402
from database import close_database, delete_claim, get_claim_packet, initialize_database, list_claims, save_claim  # noqa: E402
from groq_client import GroqAPIError, close_client, conversation_response  # noqa: E402
from policies import (  # noqa: E402
    BLOCKING_FIELD_QUESTIONS,
    DOCUMENT_KEYS,
    _positive_safety_concerns,
)
from policy_directory import lookup_policy, policy_status_headline  # noqa: E402
from schemas import ClaimClassification, ClaimNarrative  # noqa: E402

logger = logging.getLogger(__name__)
SESSION_TTL = 30 * 60
MAX_SESSIONS = 32
MAX_PHOTOS = 20
MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_PHOTO_BYTES = 800_000
ALLOWED_AUDIO_TYPES = {
    "audio/webm",
    "audio/ogg",
    "audio/wav",
    "audio/x-wav",
    "audio/mp4",
    "audio/mpeg",
    "audio/mp3",
}
VALID_DOCUMENT_TYPES = set(DOCUMENT_KEYS.values())
WHISPER_PROMPT = (
    "Insurance claim intake. Common terms include policy number, date of loss, "
    "deductible, adjuster, repair estimate, claimant, and policyholder."
)
CHAT_SYSTEM_PROMPT = """
You are a calm, concise insurance claim intake assistant. Speak directly to the
claimant, acknowledge what they said, and ask at most one useful next question.
Use only the supplied conversation and claim state. Do not promise coverage,
payment, claim approval, or a timeline. If the person describes immediate danger
or injury, advise them to contact local emergency services or the relevant
qualified professional. Do not claim to see or analyze photographs.
"""

_whisper_model: Any = None
_whisper_lock = threading.Lock()


class TurnRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    turn_id: str | None = Field(default=None, max_length=100)


class EvidenceRequest(BaseModel):
    image_data_url: str = Field(min_length=30, max_length=1_100_000)
    caption: str = Field(default="", max_length=1000)
    document_types: list[str] = Field(default_factory=list, max_length=8)


class SessionResponse(BaseModel):
    session_id: str
    model: str
    has_api_key: bool
    state: dict[str, Any]


@dataclass
class IntakeSession:
    session_id: str
    transcript: list[dict[str, str]] = field(default_factory=list)
    normalized_claim: dict[str, Any] | None = None
    classification: dict[str, Any] | None = None
    route: str = "needs_docs"
    policy_record: dict[str, Any] | None = None
    tool_activity: list[dict[str, Any]] = field(default_factory=list)
    last_workflow_key: str | None = None
    last_workflow: dict[str, Any] | None = None
    evidence_photos: list[dict[str, Any]] = field(default_factory=list)
    owner: str = ""
    updated_at: float = field(default_factory=time.monotonic)
    revision: int = 0
    deleted: bool = False
    workflow_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


sessions: dict[str, IntakeSession] = {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await initialize_database()

    async def sweep() -> None:
        while True:
            await asyncio.sleep(60)
            await cleanup_sessions()

    cleanup_task = asyncio.create_task(sweep())
    try:
        yield
    finally:
        cleanup_task.cancel()
        await asyncio.gather(cleanup_task, return_exceptions=True)
        for session in list(sessions.values()):
            await discard_session(session)
        await close_client()
        await close_database()


app = FastAPI(title="Insurance Claim Intake API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)


def _has_api_key() -> bool:
    return bool(os.getenv("GROQ_API_KEY", "").strip())


def append_turn(session: IntakeSession, speaker: str, text: str, turn_id: str | None = None) -> str:
    text = text.strip()[:8000]
    turn_id = turn_id or uuid.uuid4().hex
    if any(turn.get("id") == turn_id for turn in session.transcript):
        return turn_id
    if len(session.transcript) >= 300 or sum(len(turn["text"]) for turn in session.transcript) + len(text) > 64000:
        raise ValueError("This intake reached its conversation limit. Download the packet and start a new intake.")
    session.transcript.append({"id": turn_id, "speaker": speaker, "text": text})
    if speaker == "Claimant":
        session.revision += 1
    session.updated_at = time.monotonic()
    return turn_id


async def _persist_session(session: IntakeSession) -> None:
    evidence_metadata = [
        {key: value for key, value in photo.items() if key != "data_url"}
        for photo in session.evidence_photos
    ]
    await save_claim(
        session_id=session.session_id,
        turns=session.transcript,
        workflow=session.last_workflow,
        evidence_metadata=evidence_metadata,
    )


def _claimant_text(session: IntakeSession) -> str:
    return "\n".join(
        f"[{turn.get('id', index)}] {turn['speaker']}: {turn['text']}"
        for index, turn in enumerate(session.transcript)
    )


def _intake_text(session: IntakeSession) -> str:
    return (
        f"Reference clock: {datetime.now().astimezone().isoformat()}\n"
        f"Role-labeled dialogue:\n{_claimant_text(session)}"
    )


def _status(value: Any, urgent: bool = False) -> str:
    text = str(value or "").strip().lower()
    if urgent:
        return "urgent"
    if text in {"", "unknown", "not specified", "unspecified", "n/a", "none", "not provided", "not captured yet"}:
        return "missing"
    return "complete"


def _join(items: list[str], fallback: str) -> str:
    return ", ".join(items) if items else fallback


def _field(label: str, value: Any, source: str = "Groq extraction", urgent: bool = False) -> dict[str, str]:
    status = _status(value, urgent=urgent)
    display = value if status != "missing" else f"Missing: {label.lower()}"
    return {
        "label": label,
        "value": str(display),
        "status": status,
        "source": "-" if status == "missing" else source,
    }


def _items_containing(items: list[str], needles: list[str], fallback: str = "Unknown") -> str:
    matches = [item for item in items if any(needle in item.lower() for needle in needles)]
    return _join(matches, fallback)


def _find_text(claim: ClaimNarrative, needles: list[str]) -> str:
    text = " | ".join(
        [claim.loss_description, *claim.evidence_available, *claim.documents_mentioned, *claim.parties_involved]
    )
    return text if any(needle in text.lower() for needle in needles) else "not specified"


def _find_report(claim: ClaimNarrative) -> str:
    text = " | ".join([*claim.evidence_available, *claim.documents_mentioned, claim.loss_description])
    return text if any(term in text.lower() for term in ["police", "report", "case number", "incident"]) else "not specified"


def _policy_fields(session: IntakeSession, counted) -> dict[str, dict[str, str]]:
    record = session.policy_record
    source = "Policy directory lookup"
    if not record:
        return {
            "policyStatus": counted(_field("Policy status", "")),
            "policyLine": counted(_field("Policy line", "")),
            "deductible": counted(_field("Deductibles", "")),
            "coverages": counted(_field("Coverages on file", "")),
        }
    if not record.get("found"):
        return {
            "policyStatus": counted(
                _field("Policy status", "Not found - confirm number", source=source, urgent=True)
            ),
            "policyLine": counted(_field("Policy line", "")),
            "deductible": counted(_field("Deductibles", "")),
            "coverages": counted(_field("Coverages on file", "")),
        }
    deductibles = ", ".join(
        f"{name.replace('_', ' ')} ${int(amount):,}"
        for name, amount in record.get("deductibles", {}).items()
    )
    return {
        "policyStatus": counted(
            _field(
                "Policy status",
                policy_status_headline(record),
                source=source,
                urgent=str(record.get("status")) != "active",
            )
        ),
        "policyLine": counted(_field("Policy line", record.get("policy_line", ""), source=source)),
        "deductible": counted(_field("Deductibles", deductibles or "None listed", source=source)),
        "coverages": counted(
            _field("Coverages on file", "; ".join(record.get("coverages", [])), source=source)
        ),
    }


def _workflow_events(
    session: IntakeSession,
    validation: dict[str, Any],
    coverage: dict[str, Any],
    fraud_gate: dict[str, Any],
    previous_route: str,
) -> list[dict[str, str]]:
    events = [{
        "tone": "success",
        "title": "Groq extraction complete",
        "detail": f"Updated structured claim facts using {MODEL}.",
        "rule": "LLM-001",
    }]
    if validation.get("missing_fields"):
        events.append({
            "tone": "warning",
            "title": "Missing intake facts",
            "detail": ", ".join(validation["missing_fields"]),
            "rule": "INTAKE-001",
        })
    for finding in coverage.get("findings", []):
        tone = "danger" if finding["required_action"] == "emergency_escalation" else "warning"
        events.append({
            "tone": tone,
            "title": finding["message"],
            "detail": f"Required action: {finding['required_action']}.",
            "rule": finding["rule_id"],
        })
    for signal in fraud_gate.get("signals", []):
        events.append({
            "tone": "danger" if signal.get("route_to_emergency") else "warning",
            "title": signal["message"],
            "detail": "Deterministic fraud/safety gate signal.",
            "rule": signal["signal_id"],
        })
    route = fraud_gate.get("final_routing_decision", coverage.get("routing_decision"))
    if route != previous_route:
        events.append({
            "tone": "danger" if route == "emergency_escalation" else "success",
            "title": "Routing changed",
            "detail": f"{previous_route} -> {route}.",
            "rule": "ROUTE-001",
        })
    return events


def _ui_state(
    session: IntakeSession,
    workflow: dict[str, Any],
    previous_route: str | None = None,
) -> dict[str, Any]:
    claim = ClaimNarrative.model_validate(workflow["normalized_claim"])
    classification = ClaimClassification.model_validate(workflow["claim_classification"])
    validation = workflow["field_validation"]
    coverage = workflow["coverage_evidence_decision"]
    checklist = workflow["document_checklist"]
    fraud_gate = workflow["fraud_safety_gate"]
    packet = workflow["claim_intake_packet"]
    route = fraud_gate["final_routing_decision"]
    completed = 0

    def counted(item: dict[str, str]) -> dict[str, str]:
        nonlocal completed
        if item["status"] in {"complete", "urgent"}:
            completed += 1
        return item

    positive_safety = _positive_safety_concerns(claim)
    injury_text = _join(positive_safety, "Unknown")
    if not positive_safety and any(
        fact.status == "absent" and fact.category == "injury" for fact in claim.safety_facts
    ):
        injury_text = "No injuries reported"
    evidence_text = _join(claim.evidence_available, "Not captured yet")
    required_documents = [item["item"] for item in checklist.get("items", [])]
    fields = {
        "claimant": counted(_field("Claimant name", claim.policyholder_name)),
        "policy": counted(_field("Policy number", claim.policy_number)),
        "contact": counted(_field("Contact method", claim.contact_method)),
        "type": counted(_field("Claim type", classification.claim_type.replace("_", " "))),
        "date": counted(_field("Date of loss", claim.date_of_loss)),
        "time": counted(_field("Reported date", claim.reported_date)),
        "location": counted(_field("Location", claim.loss_location)),
        "description": counted(_field("Loss description", claim.loss_description)),
        "injuries": counted(_field("Injuries", injury_text, urgent=bool(positive_safety))),
        "hazards": counted(_field(
            "Hazards present",
            _items_containing(claim.injuries_or_safety_concerns, ["hazard", "unsafe"]),
        )),
        "medical": counted(_field(
            "Medical attention",
            _items_containing(claim.injuries_or_safety_concerns, ["medical", "care", "hospital"]),
        )),
        "police": counted(_field("Report number", _find_report(claim))),
        "photos": counted(_field("Evidence available", evidence_text)),
        "tow": counted(_field("Tow info", _find_text(claim, ["tow", "storage"]))),
        "otherDriver": counted(_field(
            "Other driver info",
            _find_text(claim, ["other driver", "driver", "plate", "witness"]),
        )),
        **_policy_fields(session, counted),
    }
    required_fields = list(BLOCKING_FIELD_QUESTIONS)
    valid_facts = sum(
        _status(getattr(claim, key)) == "complete" and key not in validation.get("missing_fields", [])
        for key in required_fields
    )
    if any("date" in item for item in validation.get("missing_fields", [])) and _status(claim.date_of_loss) == "complete":
        valid_facts = max(0, valid_facts - 1)
    documents = checklist.get("items", [])
    progress = round(
        100
        * (valid_facts + sum(document["already_provided"] for document in documents))
        / max(1, len(required_fields) + len(documents))
    )
    evidence_manifest = [
        {key: value for key, value in photo.items() if key != "data_url"}
        for photo in session.evidence_photos
    ]
    packet_markdown = packet["markdown"] + "\n## Captured evidence\n"
    for photo in session.evidence_photos:
        packet_markdown += (
            f"- [{photo['id']}](evidence/{photo['id']}.jpg): {photo['caption']} — "
            f"claimant capture, not analyzed; captured {photo['captured_at']}\n"
        )
    if not evidence_manifest:
        packet_markdown += "No evidence captured.\n"
    packet_markdown += "\nThis packet has not been submitted to an adjuster yet.\n"
    return {
        "session_id": session.session_id,
        "revision": session.revision,
        "route": route,
        "progress": progress,
        "evidence_manifest": evidence_manifest,
        "fields": fields,
        "transcript": session.transcript,
        "events": _workflow_events(
            session,
            validation,
            coverage,
            fraud_gate,
            previous_route if previous_route is not None else session.route,
        ),
        "policy": session.policy_record,
        "tool_activity": session.tool_activity[-12:],
        "missing_blockers": validation.get("missing_fields", []),
        "documents": documents,
        "evidence_photos": session.evidence_photos,
        "camera_notes": [],
        "severity": classification.severity,
        "claim_type": classification.claim_type.replace("_", " "),
        "handoff": {
            "Summary": packet["adjuster_handoff_summary"],
            "Priority": f"{classification.severity.title()} - {classification.severity_rationale}",
            "Required actions": _join(required_documents, "No additional documents identified by current rules."),
            "Attachments": evidence_text,
            "Next best action": packet["claimant_next_message"],
        },
        "packet_markdown": packet_markdown,
        "model": MODEL,
    }


def _state_from_workflow(session: IntakeSession, workflow: dict[str, Any]) -> dict[str, Any]:
    previous_route = session.route
    session.normalized_claim = workflow["normalized_claim"]
    session.classification = workflow["claim_classification"]
    number = str(session.normalized_claim.get("policy_number", "")).strip()
    session.policy_record = (
        None if number.lower() in {"", "unknown", "not specified"} else lookup_policy(number)
    )
    session.route = workflow["fraud_safety_gate"]["final_routing_decision"]
    return _ui_state(session, workflow, previous_route)


def _current_ui_state(session: IntakeSession) -> dict[str, Any]:
    return _state_from_workflow(session, session.last_workflow or build_initial_workflow_state())


async def _run_workflow_cached(session: IntakeSession) -> dict[str, Any]:
    async with session.workflow_lock:
        while not session.deleted:
            revision = session.revision
            key = str(revision)
            if session.last_workflow is not None and session.last_workflow_key == key:
                return session.last_workflow
            received = [
                {"id": photo["id"], "document_types": photo.get("document_types", [])}
                for photo in session.evidence_photos
            ]
            workflow = await run_claim_workflow(
                _intake_text(session),
                session_id=session.session_id,
                received_evidence=received,
            )
            if session.deleted:
                raise asyncio.CancelledError()
            if revision != session.revision:
                continue
            session.last_workflow_key = key
            session.last_workflow = workflow
            session.tool_activity = [
                {
                    "id": f"groq-{revision}",
                    "name": "groq_intake",
                    "phase": "done",
                    "headline": "Structured claim facts updated.",
                    "model": MODEL,
                },
                {
                    "id": f"policy-{revision}",
                    "name": "policy_rules",
                    "phase": "done",
                    "headline": "Safety, evidence, and routing rules applied.",
                    "model": "deterministic",
                },
            ]
            _state_from_workflow(session, workflow)
            await _persist_session(session)
            return workflow
        raise asyncio.CancelledError()


def _conversation_messages(session: IntakeSession, state: dict[str, Any]) -> list[dict[str, str]]:
    context = {
        "claim_fields": {
            key: value["value"]
            for key, value in state["fields"].items()
            if not str(value["value"]).startswith("Missing:")
        },
        "routing": state["route"],
        "severity": state["severity"],
        "next_intake_question": state["handoff"]["Next best action"],
    }
    messages = [
        {"role": "system", "content": CHAT_SYSTEM_PROMPT.strip()},
        {
            "role": "system",
            "content": "Current structured intake state (use as context, not as verified coverage): "
            + json.dumps(context, ensure_ascii=True),
        },
    ]
    for turn in session.transcript[-40:]:
        if turn["speaker"] in {"Claimant", "Agent"}:
            messages.append({
                "role": "user" if turn["speaker"] == "Claimant" else "assistant",
                "content": turn["text"],
            })
    return messages


def _error_response(error: GroqAPIError, state: dict[str, Any]) -> JSONResponse:
    logger.warning("Groq request failed: status=%s detail=%s", error.status_code, error)
    status = error.status_code if error.status_code and 400 <= error.status_code < 600 else 502
    return JSONResponse(
        status_code=status,
        content={"error": str(error), "state": state},
    )


async def _process_claimant_turn(
    session: IntakeSession,
    text: str,
    *,
    turn_id: str | None = None,
) -> dict[str, Any] | JSONResponse:
    try:
        append_turn(session, "Claimant", text, turn_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await _persist_session(session)
    try:
        workflow = await _run_workflow_cached(session)
        state = _state_from_workflow(session, workflow)
        reply = await conversation_response(_conversation_messages(session, state))
    except GroqAPIError as exc:
        return _error_response(exc, _current_ui_state(session))
    append_turn(session, "Agent", reply)
    await _persist_session(session)
    state = _current_ui_state(session)
    return {"state": state, "reply": reply}


def _transcribe_audio(data: bytes) -> str:
    global _whisper_model
    from faster_whisper import WhisperModel

    if _whisper_model is None:
        with _whisper_lock:
            if _whisper_model is None:
                _whisper_model = WhisperModel(
                    os.getenv("WHISPER_MODEL", "small"),
                    device="cpu",
                    compute_type="int8",
                )
    segments, _ = _whisper_model.transcribe(
        io.BytesIO(data),
        vad_filter=True,
        initial_prompt=WHISPER_PROMPT,
    )
    return " ".join(segment.text.strip() for segment in segments).strip()


def allowed_origin(origin: str | None, host: str, scheme: str = "http") -> bool:
    return bool(origin) and origin in set(_cors_origins()) | {f"{scheme}://{host}"}


def local_host(host: str) -> bool:
    return host.split(":")[0] in {"localhost", "127.0.0.1"}


@app.middleware("http")
async def local_access(request: Request, call_next):
#     if (
#         not local_host(request.headers.get("host", ""))
#         or request.client is None
#         or request.client.host not in {"127.0.0.1", "::1", "testclient"}
#     ):
#         return Response("This demo accepts local connections only.", status_code=403)
    origin = request.headers.get("origin")
    if (origin and not allowed_origin(origin, request.headers.get("host", ""), request.url.scheme)) or (
        request.method not in {"GET", "HEAD", "OPTIONS"} and not origin
    ):
        return Response("Origin not allowed", status_code=403)
    try:
        length = int(request.headers.get("content-length", 0) or 0)
    except ValueError:
        return Response("Invalid Content-Length", status_code=400)
    path = request.url.path
    limit = MAX_AUDIO_BYTES if path.endswith("/voice") else 1_100_000 if path.endswith("/evidence") else 16000
    if path.startswith("/api") and length > limit:
        return Response("Request too large", status_code=413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


async def discard_session(session: IntakeSession, *, delete_persisted: bool = False) -> None:
    if delete_persisted:
        await delete_claim(session.session_id)
    session.deleted = True
    sessions.pop(session.session_id, None)
    session.evidence_photos.clear()


async def cleanup_sessions() -> None:
    for session in list(sessions.values()):
        if time.monotonic() - session.updated_at > SESSION_TTL:
            await discard_session(session)


def owned_session(session_id: str, owner: str | None) -> IntakeSession:
    session = sessions.get(session_id)
    if not session or session.deleted or not owner or not secrets.compare_digest(session.owner, owner):
        raise HTTPException(404, "Intake not found or expired. Start a new intake.")
    if time.monotonic() - session.updated_at > SESSION_TTL:
        raise HTTPException(410, "Intake expired. Start a new intake.")
    session.updated_at = time.monotonic()
    return session


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "model": MODEL,
        "has_api_key": _has_api_key(),
        "whisper_model": os.getenv("WHISPER_MODEL", "small"),
        "whisper_loaded": _whisper_model is not None,
        "speech_output": "browser",
        "document_types": sorted(VALID_DOCUMENT_TYPES),
    }


@app.post("/api/sessions", response_model=SessionResponse)
async def create_session(request: Request, response: Response) -> SessionResponse:
    await cleanup_sessions()
    owner = request.cookies.get("intake_owner") or secrets.token_urlsafe(32)
    if len(sessions) >= MAX_SESSIONS or sum(session.owner == owner for session in sessions.values()) >= 4:
        raise HTTPException(429, "Too many intakes. Close or reset an existing intake first.")
    session = IntakeSession(session_id=uuid.uuid4().hex, owner=owner)
    append_turn(
        session,
        "Agent",
        "I can start the claim while we talk. First, are you and everyone else in a safe place?",
    )
    session.last_workflow = build_initial_workflow_state()
    session.last_workflow_key = str(session.revision)
    await _persist_session(session)
    sessions[session.session_id] = session
    response.set_cookie(
        "intake_owner",
        owner,
        httponly=True,
        samesite="strict",
        max_age=SESSION_TTL,
        secure=request.url.scheme == "https",
    )
    return SessionResponse(
        session_id=session.session_id,
        model=MODEL,
        has_api_key=_has_api_key(),
        state=_current_ui_state(session),
    )


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str, request: Request) -> dict[str, Any]:
    session = owned_session(session_id, request.cookies.get("intake_owner"))
    return {
        "session_id": session.session_id,
        "state": _current_ui_state(session),
        "has_api_key": _has_api_key(),
    }


@app.delete("/api/sessions/{session_id}")
async def delete_session(session_id: str, request: Request) -> dict[str, bool]:
    session = owned_session(session_id, request.cookies.get("intake_owner"))
    await discard_session(session, delete_persisted=False)
    return {"deleted": True}


@app.post("/api/sessions/{session_id}/turn")
async def text_turn(session_id: str, payload: TurnRequest, request: Request):
    session = owned_session(session_id, request.cookies.get("intake_owner"))
    result = await _process_claimant_turn(session, payload.text, turn_id=payload.turn_id)
    if isinstance(result, JSONResponse):
        return result
    return result


@app.post("/api/sessions/{session_id}/voice")
async def voice_turn(session_id: str, request: Request):
    session = owned_session(session_id, request.cookies.get("intake_owner"))
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in ALLOWED_AUDIO_TYPES:
        raise HTTPException(415, "Unsupported audio format. Record audio using the browser microphone control.")
    audio = await request.body()
    if not audio or len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "Audio must be non-empty and no larger than 25 MB.")
    try:
        transcript = await asyncio.to_thread(_transcribe_audio, audio)
    except (FFmpegError, OSError, RuntimeError, ValueError) as exc:
        logger.exception("Local Whisper could not decode the submitted audio.")
        raise HTTPException(422, "Whisper could not decode this recording. Try recording again.") from exc
    if not transcript:
        raise HTTPException(422, "Whisper did not detect speech. Try speaking a little longer.")
    result = await _process_claimant_turn(session, transcript)
    if isinstance(result, JSONResponse):
        return result
    result["transcription"] = transcript
    return result


@app.post("/api/sessions/{session_id}/evidence")
async def capture_evidence(session_id: str, payload: EvidenceRequest, request: Request):
    session = owned_session(session_id, request.cookies.get("intake_owner"))
    header, separator, encoded = payload.image_data_url.partition(",")
    if not separator or header.strip().lower() != "data:image/jpeg;base64":
        raise HTTPException(415, "Evidence capture must be a JPEG image.")
    try:
        image = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise HTTPException(400, "Invalid image encoding.") from exc
    if not image or len(image) > MAX_PHOTO_BYTES or not image.startswith(b"\xff\xd8\xff"):
        raise HTTPException(413, "Evidence photo is invalid or exceeds the 800 KB limit.")
    if len(session.evidence_photos) >= MAX_PHOTOS:
        raise HTTPException(409, "Evidence limit reached. Download this packet before starting another intake.")
    invalid_types = set(payload.document_types) - VALID_DOCUMENT_TYPES
    if invalid_types:
        raise HTTPException(422, "Evidence includes an unsupported document type.")
    evidence_id = uuid.uuid4().hex
    photo = {
        "id": evidence_id,
        "data_url": payload.image_data_url,
        "caption": payload.caption.strip() or "Claimant camera capture",
        "confirmed": False,
        "evidence_type": "claimant camera capture",
        "document_types": sorted(set(payload.document_types)),
        "captured_at": datetime.now().astimezone().isoformat(),
    }
    session.evidence_photos.append(photo)
    session.revision += 1
    session.updated_at = time.monotonic()
    await _persist_session(session)
    try:
        workflow = await _run_workflow_cached(session)
        state = _state_from_workflow(session, workflow)
    except GroqAPIError as exc:
        return _error_response(exc, _current_ui_state(session))
    return {"state": state, "evidence_id": evidence_id}


@app.get("/api/sessions/{session_id}/packet")
def download_packet(session_id: str, request: Request) -> Response:
    session = owned_session(session_id, request.cookies.get("intake_owner"))
    state = _current_ui_state(session)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("claim.md", state["packet_markdown"])
        archive.writestr("evidence.json", json.dumps(state["evidence_manifest"], indent=2))
        for photo in session.evidence_photos:
            archive.writestr(
                f"evidence/{photo['id']}.jpg",
                base64.b64decode(photo["data_url"].split(",", 1)[1]),
            )
    return Response(
        buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="claim-packet.zip"'},
    )


@app.get("/api/claims")
async def get_all_claims() -> dict[str, Any]:
    factory_available = bool(os.getenv("DATABASE_URL", "").strip()) and not os.getenv("FNOL_DISABLE_DATABASE", "").strip().lower() in {"1", "true", "yes"}
    claims = await list_claims()
    return {"claims": claims, "db_configured": factory_available}


@app.get("/api/claims/{session_id}/packet")
async def get_persisted_packet(session_id: str) -> dict[str, str]:
    markdown = await get_claim_packet(session_id)
    if markdown is None:
        raise HTTPException(404, "Packet not found.")
    return {"markdown": markdown}


@app.get("/dashboard")
@app.get("/dashboard.html")
def dashboard() -> FileResponse:
    return FileResponse(DEMO_DIR / "dashboard.html")


@app.get("/dashboard.js")
def dashboard_js() -> FileResponse:
    return FileResponse(DEMO_DIR / "dashboard.js", media_type="text/javascript")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(DEMO_DIR / "index.html")


@app.get("/index.html")
def index_alias() -> FileResponse:
    return FileResponse(DEMO_DIR / "index.html")


@app.get("/app.js")
def javascript() -> FileResponse:
    return FileResponse(DEMO_DIR / "app.js", media_type="text/javascript")


@app.get("/styles.css")
def styles() -> FileResponse:
    return FileResponse(DEMO_DIR / "styles.css", media_type="text/css")
