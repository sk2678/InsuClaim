"""Stateless Groq API helpers for claim extraction and conversation."""

from __future__ import annotations

import os
from typing import Any, TypeVar

from openai import APIConnectionError, APIStatusError, AsyncOpenAI
from pydantic import BaseModel, ValidationError

MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b").strip() or "openai/gpt-oss-20b"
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


def _strict_schema(value: Any) -> Any:
    if isinstance(value, list):
        return [_strict_schema(item) for item in value]
    if not isinstance(value, dict):
        return value

    schema = {
        key: _strict_schema(item)
        for key, item in value.items()
        if key != "default"
    }
    if schema.get("type") == "object":
        properties = schema.get("properties", {})
        if isinstance(properties, dict):
            schema["required"] = list(properties)
        schema["additionalProperties"] = False
    return schema


async def structured_completion(
    schema: type[T],
    *,
    system_prompt: str,
    user_prompt: str,
) -> T:
    response_schema = _strict_schema(schema.model_json_schema())
    try:
        response = await _get_client().chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__.lower(),
                    "strict": True,
                    "schema": response_schema,
                },
            },
        )
    except APIStatusError as exc:
        raise GroqAPIError(_status_error_message(exc), exc.status_code) from exc
    except APIConnectionError as exc:
        raise GroqAPIError("Could not connect to the Groq API. Check the network and try again.") from exc

    if not response.choices:
        raise GroqAPIError("Groq returned no structured claim data.")
    content = response.choices[0].message.content
    if not content or not content.strip():
        raise GroqAPIError("Groq returned no structured claim data.")
    try:
        return schema.model_validate_json(content)
    except ValidationError as exc:
        raise GroqAPIError(f"Groq returned JSON that did not match {schema.__name__}.") from exc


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
