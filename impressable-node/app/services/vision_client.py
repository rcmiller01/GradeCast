"""
Vision client with pluggable VLM backend.

Supports three transports (toggled by VLM_PROVIDER env var / Settings):
  - "ollama"      → local/cloud Ollama API (Qwen, LLaVA, etc.)
  - "anthropic"   → Anthropic Messages API (Haiku, Sonnet, etc.)
  - "openrouter"  → OpenRouter API (Qwen2.5-VL, Gemma, etc.)

All return ``dict | None`` from ``analyze_image()``.
"""

import base64
import json
import logging
import re
import time
from pathlib import Path
from typing import Optional

import httpx

from app.config import Settings
from app.harness.usage_context import (
    OpenRouterJobBudgetExceeded,
    reserve_openrouter_attempt,
    write_openrouter_usage_row,
)

logger = logging.getLogger(__name__)


class VisionClient:
    """Unified vision client — Ollama or Anthropic behind the same interface."""

    def __init__(self, settings: Settings):
        self.provider = settings.vlm_provider.lower()
        self.enabled = settings.vision_model_enabled

        # Ollama config
        self.ollama_base_url = settings.ollama_base_url
        self.ollama_model = settings.vision_model_name

        # Anthropic config
        self.anthropic_api_key = settings.anthropic_api_key
        self.anthropic_model = settings.anthropic_vision_model

        # OpenRouter config
        self.openrouter_api_key = getattr(settings, "openrouter_api_key", None)
        self.openrouter_model = getattr(settings, "openrouter_vlm_model", "qwen/qwen2.5-vl-32b-instruct")

        # Cost tracking context (set via set_tracking_context before a batch)
        self._cost_tracker = None
        self._tracking_db = None
        self._tracking_user_id = None
        self._tracking_call_context = None

        # Last-call token counts (always available for telemetry)
        self.last_input_tokens = 0
        self.last_output_tokens = 0

        if self.provider == "anthropic" and not self.anthropic_api_key:
            logger.warning(
                "VLM_PROVIDER=anthropic but ANTHROPIC_API_KEY not set — "
                "falling back to ollama"
            )
            self.provider = "ollama"

        if self.provider == "openrouter" and not self.openrouter_api_key:
            logger.warning(
                "VLM_PROVIDER=openrouter but OPENROUTER_API_KEY not set — "
                "falling back to ollama"
            )
            self.provider = "ollama"

        _model_display = {
            "anthropic": self.anthropic_model,
            "openrouter": self.openrouter_model,
        }.get(self.provider, self.ollama_model)
        logger.info("VisionClient: provider=%s model=%s", self.provider, _model_display)

    def set_tracking_context(self, db=None, user_id=None, call_context=None):
        """Wire in DB session and user for cost tracking.

        Call this before a batch of VLM calls so token usage is persisted
        to vlm_usage_log.  Pass db=None to disable tracking.
        """
        if db is not None:
            from app.services.vlm_cost_tracker import vlm_cost_tracker
            self._cost_tracker = vlm_cost_tracker
        else:
            self._cost_tracker = None
        self._tracking_db = db
        self._tracking_user_id = user_id
        self._tracking_call_context = call_context

    # -- Shared helpers --------------------------------------------------------

    def _encode_image(self, image_path: str) -> str:
        with open(image_path, "rb") as f:
            return base64.b64encode(f.read()).decode("utf-8")

    @staticmethod
    def _detect_media_type(image_path: str) -> str:
        ext = Path(image_path).suffix.lower()
        return {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".gif": "image/gif",
            ".webp": "image/webp",
        }.get(ext, "image/jpeg")

    @staticmethod
    def _parse_json(text: str) -> Optional[dict]:
        """Best-effort JSON extraction from model output."""
        # 1. Direct parse
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # 2. Find first JSON object
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass

        # 3. Markdown code block
        m = re.search(r"```json\s*(\{.*?\})\s*```", text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass

        return None

    # -- Public API ------------------------------------------------------------

    async def analyze_image(self, image_path: str, prompt: str) -> Optional[dict]:
        """Send image + prompt to the configured VLM and return parsed JSON."""
        if not self.enabled:
            return None

        if self.provider == "anthropic":
            return await self._analyze_anthropic(image_path, prompt)
        elif self.provider == "openrouter":
            return await self._analyze_openrouter(image_path, prompt)
        else:
            return await self._analyze_ollama(image_path, prompt)

    # -- Ollama transport ------------------------------------------------------

    async def _analyze_ollama(
        self, image_path: str, prompt: str,
    ) -> Optional[dict]:
        try:
            encoded = self._encode_image(image_path)

            payload = {
                "model": self.ollama_model,
                "messages": [
                    {"role": "user", "content": prompt, "images": [encoded]}
                ],
                "stream": False,
                "format": "json",
                "options": {
                    "temperature": 0.2,
                    "seed": 42,
                    "top_k": 40,
                    "top_p": 0.9,
                },
            }

            timeout = httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=10.0)
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{self.ollama_base_url}/api/chat",
                    json=payload,
                    timeout=timeout,
                )
                response.raise_for_status()

                content = response.json().get("message", {}).get("content", "{}")
                self.last_raw_response = content

                result = self._parse_json(content)
                if result is None:
                    logger.error("Failed to parse JSON from Ollama response: %s", content[:200])
                return result

        except Exception as e:
            logger.exception("Ollama vision analysis failed: %s", e)
            return None

    # -- Anthropic transport ---------------------------------------------------

    async def _analyze_anthropic(
        self, image_path: str, prompt: str,
    ) -> Optional[dict]:
        try:
            encoded = self._encode_image(image_path)
            media_type = self._detect_media_type(image_path)

            # Build the prompt: ask for JSON output explicitly
            json_prompt = prompt
            if "JSON" not in prompt and "json" not in prompt:
                json_prompt = (
                    prompt + "\n\nRespond with ONLY a valid JSON object, "
                    "no markdown formatting or extra text."
                )

            payload = {
                "model": self.anthropic_model,
                "max_tokens": 2048,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": media_type,
                                    "data": encoded,
                                },
                            },
                            {
                                "type": "text",
                                "text": json_prompt,
                            },
                        ],
                    }
                ],
                "temperature": 0.0,
            }

            headers = {
                "Content-Type": "application/json",
                "x-api-key": self.anthropic_api_key,
                "anthropic-version": "2023-06-01",
            }

            timeout = httpx.Timeout(connect=10.0, read=120.0, write=10.0, pool=10.0)
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                )
                response.raise_for_status()

                resp_json = response.json()
                content = resp_json["content"][0]["text"]
                self.last_raw_response = content

                # Log token usage for cost tracking
                usage = resp_json.get("usage", {})
                in_tok = usage.get("input_tokens", 0)
                out_tok = usage.get("output_tokens", 0)
                self.last_input_tokens = in_tok
                self.last_output_tokens = out_tok
                logger.debug(
                    "Anthropic VLM: model=%s in=%d out=%d tokens",
                    self.anthropic_model, in_tok, out_tok,
                )

                # Persist token usage to vlm_usage_log if tracking is wired
                if self._cost_tracker and self._tracking_db:
                    try:
                        self._cost_tracker.record_usage(
                            db=self._tracking_db,
                            model=self.anthropic_model,
                            input_tokens=in_tok,
                            output_tokens=out_tok,
                            user_id=self._tracking_user_id,
                            context=self._tracking_call_context,
                        )
                    except Exception:
                        logger.warning(
                            "Failed to record VLM cost — non-fatal", exc_info=True
                        )

                result = self._parse_json(content)
                if result is None:
                    logger.error(
                        "Failed to parse JSON from Anthropic response: %s",
                        content[:200],
                    )
                return result

        except httpx.HTTPStatusError as e:
            logger.error(
                "Anthropic API error: %d %s",
                e.response.status_code, e.response.text[:200],
            )
            return None
        except Exception as e:
            logger.exception("Anthropic vision analysis failed: %s", e)
            return None

    # -- OpenRouter transport --------------------------------------------------

    async def _analyze_openrouter(
        self, image_path: str, prompt: str,
    ) -> Optional[dict]:
        """Send image + prompt via OpenRouter (OpenAI-compatible API)."""
        started = time.monotonic()
        attempt_reserved = False
        usage_written = False
        try:
            encoded = self._encode_image(image_path)
            media_type = self._detect_media_type(image_path)

            json_prompt = prompt
            if "JSON" not in prompt and "json" not in prompt:
                json_prompt = (
                    prompt + "\n\nRespond with ONLY a valid JSON object, "
                    "no markdown formatting or extra text."
                )

            payload = {
                "model": self.openrouter_model,
                "max_tokens": 2048,
                "temperature": 0.0,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:{media_type};base64,{encoded}",
                                },
                            },
                            {
                                "type": "text",
                                "text": json_prompt,
                            },
                        ],
                    }
                ],
            }

            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.openrouter_api_key}",
            }

            timeout = httpx.Timeout(connect=10.0, read=120.0, write=10.0, pool=10.0)
            async with httpx.AsyncClient() as client:
                await reserve_openrouter_attempt()
                attempt_reserved = True
                response = await client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                )
                response.raise_for_status()

                resp_json = response.json()
                write_openrouter_usage_row(
                    model=self.openrouter_model,
                    response_payload=resp_json,
                    latency_ms=(time.monotonic() - started) * 1000,
                )
                usage_written = True
                content = resp_json["choices"][0]["message"]["content"]
                self.last_raw_response = content

                # Token tracking (OpenAI-compatible usage block)
                usage = resp_json.get("usage", {})
                in_tok = usage.get("prompt_tokens", 0)
                out_tok = usage.get("completion_tokens", 0)
                self.last_input_tokens = in_tok
                self.last_output_tokens = out_tok
                logger.debug(
                    "OpenRouter VLM: model=%s in=%d out=%d tokens",
                    self.openrouter_model, in_tok, out_tok,
                )

                # Persist token usage if tracking is wired
                if self._cost_tracker and self._tracking_db:
                    try:
                        self._cost_tracker.record_usage(
                            db=self._tracking_db,
                            model=self.openrouter_model,
                            input_tokens=in_tok,
                            output_tokens=out_tok,
                            user_id=self._tracking_user_id,
                            context=self._tracking_call_context,
                        )
                    except Exception:
                        logger.warning(
                            "Failed to record VLM cost — non-fatal", exc_info=True
                        )

                result = self._parse_json(content)
                if result is None:
                    logger.error(
                        "Failed to parse JSON from OpenRouter response: %s",
                        content[:200],
                    )
                return result

        except OpenRouterJobBudgetExceeded:
            raise
        except httpx.HTTPStatusError as e:
            if attempt_reserved and not usage_written:
                write_openrouter_usage_row(
                    model=self.openrouter_model,
                    response_payload={},
                    latency_ms=(time.monotonic() - started) * 1000,
                    error=str(e),
                )
            logger.error(
                "OpenRouter API error: %d %s",
                e.response.status_code, e.response.text[:200],
            )
            return None
        except Exception as e:
            if attempt_reserved and not usage_written:
                write_openrouter_usage_row(
                    model=self.openrouter_model,
                    response_payload={},
                    latency_ms=(time.monotonic() - started) * 1000,
                    error=str(e),
                )
            logger.exception("OpenRouter vision analysis failed: %s", e)
            return None
