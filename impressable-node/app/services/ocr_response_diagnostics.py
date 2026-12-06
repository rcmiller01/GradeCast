"""Classify observable OCR response failures without retaining provider text.

A length finish reason establishes truncation. Incomplete-looking JSON alone
remains malformed_json; this module never guesses a historical parser cause.
"""
from collections.abc import Mapping
from hashlib import sha256
from typing import Any
import json
import httpx

from app.models.ocr_diagnostics import OCRResponseDiagnostics

_FINISH_REASONS = {"stop", "length", "max_tokens", "content_filter", "tool_calls", "error"}


def _token_count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 10_000_000 else None


def _fingerprint(content: str | bytes) -> dict:
    value = content.encode("utf-8", errors="replace") if isinstance(content, str) else content
    return {"response_sha256": sha256(value).hexdigest(), "response_bytes": len(value)}


def completion_text(data: Any) -> str | None:
    """None means an invalid envelope; empty content remains an observed empty read."""
    if not isinstance(data, Mapping):
        return None
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        return None
    message = choices[0].get("message")
    if not isinstance(message, Mapping):
        return None
    content = message.get("content")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list) and all(isinstance(item, Mapping) and isinstance(item.get("text"), str) for item in content):
        return "\n".join(item["text"] for item in content)
    return None


def classify_completion(data: Any, text: str | None, parsed: Any, *, max_tokens: int, http_status: int = 200, response_body: bytes | None = None) -> OCRResponseDiagnostics:
    value = data if isinstance(data, Mapping) else {}
    choices = value.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], Mapping) else {}
    finish = choice.get("finish_reason")
    finish = finish if isinstance(finish, str) and finish in _FINISH_REASONS else "unknown"
    if value.get("error") or choice.get("error") or finish in {"error", "content_filter"}:
        category = "provider_error"
    elif text is None:
        category = "invalid_envelope"
    elif finish in {"length", "max_tokens"}:
        category = "truncated_output"
    elif not text.strip():
        category = "empty_output"
    elif parsed is None:
        category = "invalid_payload" if text.strip() == "null" else "malformed_json"
    elif isinstance(parsed, Mapping) and parsed.get("error"):
        category = "provider_error"
    elif not isinstance(parsed, Mapping) or (parsed.get("fields") is not None and not isinstance(parsed["fields"], Mapping)) or (parsed.get("raw_lines") is not None and not isinstance(parsed["raw_lines"], list)):
        category = "invalid_payload"
    else:
        category = "success"
    usage = value.get("usage") if isinstance(value.get("usage"), Mapping) else {}
    return OCRResponseDiagnostics(category=category, finish_reason=finish,
        **(_fingerprint(text) if text is not None else _fingerprint(response_body) if response_body is not None else {}),
        fingerprint_scope="message_content" if text is not None else "response_body" if response_body is not None else "none", http_status=http_status,
        completion_tokens=_token_count(usage.get("completion_tokens")), max_tokens=_token_count(max_tokens))


def exception_diagnostics(exc: Exception, *, max_tokens: int | None = None, response: httpx.Response | None = None) -> OCRResponseDiagnostics:
    if isinstance(exc, httpx.HTTPStatusError):
        category = "provider_error"; response = exc.response
    elif isinstance(exc, httpx.TimeoutException):
        category = "timeout"
    elif isinstance(exc, httpx.RequestError):
        category = "transport_error"
    elif isinstance(exc, json.JSONDecodeError):
        category = "invalid_envelope"
    else:
        category = "internal_error"
    return OCRResponseDiagnostics(category=category,
        **(_fingerprint(response.content) if response is not None else {}),
        fingerprint_scope="response_body" if response is not None else "none",
        http_status=response.status_code if response is not None else None,
        max_tokens=_token_count(max_tokens))


def safe_exception_name(exc: Exception) -> str:
    known = {"PermissionError", "FileNotFoundError", "RuntimeError", "ValueError", "TypeError", "OSError", "ConnectionError", "TimeoutError", "HTTPStatusError", "ConnectError", "ReadTimeout", "ConnectTimeout"}
    name = type(exc).__name__
    return name if name in known else "Exception"
