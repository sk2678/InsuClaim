"""Stateless Groq API helpers for claim extraction and conversation."""

from __future__ import annotations

import json as _json
import os
from typing import Any, TypeVar

from openai import APIConnectionError, APIStatusError, AsyncOpenAI
from pydantic import BaseModel, ValidationError

MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip() or "openai/gpt-oss-120b"
_client: AsyncOpenAI | None = None
T = TypeVar("T", bound=BaseModel)


class GroqAPIError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _status_error_message(exc: APIStatusError) -> str:
    body = exc.body
    detail = None
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict):
            detail = error.get("message") or error.get("detail") or error.get("code")
        elif isinstance(error, str):
            detail = error
    elif isinstance(body, str):
        detail = body

    if not isinstance(detail, str) or not detail.strip():
        response = exc.response
        detail = response.text.strip() if response is not None else ""
    if not detail:
        detail = str(exc).strip()
    if not detail:
        detail = "Check your Groq API key, model, and account limits."

    detail = " ".join(detail.split())
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if api_key:
        detail = detail.replace(api_key, "[redacted]")
    return f"Groq request failed with HTTP {exc.status_code}: {detail[:500]}"


def _get_client() -> AsyncOpenAI:
    global _client
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise GroqAPIError("Missing GROQ_API_KEY. Add your Groq API key to the local .env file.")
    if _client is None:
        _client = AsyncOpenAI(
            api_key=api_key,
            base_url="https://api.groq.com/openai/v1",
            timeout=90.0,
        )
    return _client


_ENUM_FIELDS = {
    "status", "required_action", "intake_status",
    "routing_decision", "final_routing_decision", "priority",
}

_CLAIM_TYPE_MAP: dict[str, str] = {
    "home_water_damage": "home_water_damage",
    "water_damage": "home_water_damage",
    "flood": "home_water_damage",
    "pipe": "home_water_damage",
    "leak": "home_water_damage",
    "auto_collision": "auto_collision",
    "auto": "auto_collision",
    "collision": "auto_collision",
    "vehicle": "auto_collision",
    "car": "auto_collision",
    "theft_property_loss": "theft_property_loss",
    "theft": "theft_property_loss",
    "burglary": "theft_property_loss",
    "robbery": "theft_property_loss",
    "health_medical_reimbursement": "health_medical_reimbursement",
    "medical": "health_medical_reimbursement",
    "health": "health_medical_reimbursement",
    "travel_delay_cancellation": "travel_delay_cancellation",
    "travel": "travel_delay_cancellation",
    "other": "other",
}

_SEVERITY_MAP: dict[str, str] = {
    "low": "low", "minor": "low", "minimal": "low",
    "medium": "medium", "moderate": "medium", "normal": "medium",
    "high": "high", "major": "high", "significant": "high",
    "urgent": "urgent", "critical": "urgent", "emergency": "urgent",
}


def _map_claim_type(v: str) -> str:
    key = v.strip().lower().replace(" ", "_").replace("-", "_")
    if key in _CLAIM_TYPE_MAP:
        return _CLAIM_TYPE_MAP[key]
    for fragment, mapped in _CLAIM_TYPE_MAP.items():
        if fragment in key:
            return mapped
    return "other"


def _map_severity(v: str) -> str:
    key = v.strip().lower().replace(" ", "_").replace("-", "_")
    return _SEVERITY_MAP.get(key, "medium")


def _coerce_enums(obj: Any) -> Any:
    """Recursively normalise known enum string fields to their canonical values."""
    if isinstance(obj, dict):
        result = {}
        for k, v in obj.items():
            if isinstance(v, str):
                if k == "claim_type":
                    result[k] = _map_claim_type(v)
                elif k == "severity":
                    result[k] = _map_severity(v)
                elif k in _ENUM_FIELDS:
                    result[k] = v.strip().lower().replace(" ", "_").replace("-", "_")
                else:
                    result[k] = v
            else:
                result[k] = _coerce_enums(v)
        return result
    if isinstance(obj, list):
        return [_coerce_enums(item) for item in obj]
    return obj


async def _call_structured(
    schema: type[T],
    augmented_system: str,
    user_prompt: str,
) -> T:
    response = await _get_client().chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": augmented_system},
            {"role": "user", "content": user_prompt},
        ],
        response_format={"type": "json_object"},
    )
    if not response.choices:
        raise GroqAPIError("Groq returned no structured claim data.")
    content = response.choices[0].message.content
    if not content or not content.strip():
        raise GroqAPIError("Groq returned no structured claim data.")
    coerced = _coerce_enums(_json.loads(content))
    return schema.model_validate(coerced)


async def structured_completion(
    schema: type[T],
    *,
    system_prompt: str,
    user_prompt: str,
) -> T:
    schema_hint = schema.model_json_schema()
    augmented_system = (
        system_prompt.rstrip()
        + f"\n\nRespond with a single JSON object matching this schema:\n{schema_hint}"
    )
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            return await _call_structured(schema, augmented_system, user_prompt)
        except APIStatusError as exc:
            if exc.status_code == 400 and attempt == 0:
                last_exc = exc
                continue
            raise GroqAPIError(_status_error_message(exc), exc.status_code) from exc
        except APIConnectionError as exc:
            raise GroqAPIError("Could not connect to the Groq API. Check the network and try again.") from exc
        except (_json.JSONDecodeError, ValidationError) as exc:
            if attempt == 0:
                last_exc = exc
                continue
            raise GroqAPIError(f"Groq returned JSON that did not match {schema.__name__}.") from exc
    if isinstance(last_exc, APIStatusError):
        raise GroqAPIError(_status_error_message(last_exc), last_exc.status_code) from last_exc
    raise GroqAPIError(f"Groq returned JSON that did not match {schema.__name__}.") from last_exc


async def conversation_response(messages: list[dict[str, str]]) -> str:
    try:
        response = await _get_client().chat.completions.create(
            model=MODEL,
            messages=messages,
        )
    except APIStatusError as exc:
        raise GroqAPIError(_status_error_message(exc), exc.status_code) from exc
    except APIConnectionError as exc:
        raise GroqAPIError("Could not connect to the Groq API. Check the network and try again.") from exc

    if not response.choices:
        raise GroqAPIError("Groq returned an empty reply.")
    text = response.choices[0].message.content
    if not text or not text.strip():
        raise GroqAPIError("Groq returned an empty reply.")
    return text.strip()


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.close()
        _client = None


__all__ = [
    "GroqAPIError",
    "MODEL",
    "close_client",
    "conversation_response",
    "structured_completion",
]
