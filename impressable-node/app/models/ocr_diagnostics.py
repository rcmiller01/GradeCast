"""Bounded, non-content diagnostics safe to retain with identity evidence."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class OCRResponseDiagnostics(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal["ocr_response_diagnostics_v1"] = "ocr_response_diagnostics_v1"
    category: Literal["success", "empty_output", "malformed_json", "truncated_output", "provider_error", "invalid_envelope", "invalid_payload", "transport_error", "timeout", "configuration_error", "internal_error"]
    finish_reason: Literal["stop", "length", "max_tokens", "content_filter", "tool_calls", "error", "unknown"] = "unknown"
    response_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    response_bytes: int | None = Field(None, ge=0, le=2**63 - 1)
    fingerprint_scope: Literal["message_content", "response_body", "none"] = "none"
    http_status: int | None = Field(None, ge=100, le=599)
    completion_tokens: int | None = Field(None, ge=0, le=10_000_000)
    max_tokens: int | None = Field(None, ge=1, le=10_000_000)
    raw_response_retained: Literal[False] = False
