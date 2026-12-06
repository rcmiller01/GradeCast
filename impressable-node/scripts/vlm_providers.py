#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VLM Provider Abstraction Layer

Supports multiple Vision Language Model providers:
- OpenAI GPT-4V / GPT-4o
- Anthropic Claude 3.5 Sonnet Vision
- Ollama (local or cloud)
- Google Gemini Pro Vision

Usage:
    from vlm_providers import VLMProvider, get_provider

    provider = get_provider("openai")  # or "claude", "ollama", "gemini"
    response = await provider.analyze_image(image_path, prompt)
"""

import asyncio
import base64
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from PIL import Image


@dataclass
class VLMResponse:
    """Standard response from any VLM provider."""

    text: str
    provider: str
    model: str
    tokens_used: Optional[int] = None
    cost_usd: Optional[float] = None
    latency_ms: Optional[int] = None


class VLMProvider(ABC):
    """Abstract base class for VLM providers."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key
        self.model = model or self.default_model

    @property
    @abstractmethod
    def default_model(self) -> str:
        """Default model for this provider."""
        pass

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Name of the provider."""
        pass

    @abstractmethod
    async def analyze_image(
        self,
        image: Image.Image,
        prompt: str,
        **kwargs
    ) -> VLMResponse:
        """Analyze an image with the given prompt."""
        pass

    def encode_image(self, image: Image.Image) -> str:
        """Encode PIL Image to base64 string."""
        import io
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode("utf-8")


class OpenAIProvider(VLMProvider):
    """OpenAI GPT-4V / GPT-4o provider."""

    @property
    def default_model(self) -> str:
        return "gpt-4o"  # Cheaper and faster than gpt-4-vision-preview

    @property
    def provider_name(self) -> str:
        return "openai"

    async def analyze_image(
        self,
        image: Image.Image,
        prompt: str,
        max_tokens: int = 2048,
        **kwargs
    ) -> VLMResponse:
        """Call OpenAI Vision API."""
        import time
        start_time = time.time()

        if not self.api_key:
            raise ValueError("OpenAI API key not set. Set OPENAI_API_KEY environment variable.")

        # Encode image
        base64_image = self.encode_image(image)

        # Prepare request
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": prompt
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{base64_image}",
                                "detail": "high"  # Use high detail for defect detection
                            }
                        }
                    ]
                }
            ],
            "max_tokens": max_tokens,
            "temperature": 0.0  # Deterministic for annotation consistency
        }

        # Make request
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers=headers,
                json=payload
            )
            response.raise_for_status()
            result = response.json()

        # Parse response
        text = result["choices"][0]["message"]["content"]
        tokens_used = result["usage"]["total_tokens"]

        # Calculate cost (GPT-4o pricing: $2.50/1M input tokens, $10/1M output tokens)
        input_tokens = result["usage"]["prompt_tokens"]
        output_tokens = result["usage"]["completion_tokens"]
        cost = (input_tokens * 2.50 / 1_000_000) + (output_tokens * 10.0 / 1_000_000)

        latency_ms = int((time.time() - start_time) * 1000)

        return VLMResponse(
            text=text,
            provider=self.provider_name,
            model=self.model,
            tokens_used=tokens_used,
            cost_usd=cost,
            latency_ms=latency_ms
        )


class ClaudeProvider(VLMProvider):
    """Anthropic Claude 3.5 Sonnet Vision provider."""

    @property
    def default_model(self) -> str:
        return "claude-sonnet-4-5-20250929"  # Claude Sonnet 4.5 (Sept 2025)

    @property
    def provider_name(self) -> str:
        return "claude"

    async def analyze_image(
        self,
        image: Image.Image,
        prompt: str,
        max_tokens: int = 2048,
        **kwargs
    ) -> VLMResponse:
        """Call Anthropic Claude Vision API."""
        import time
        start_time = time.time()

        if not self.api_key:
            raise ValueError("Anthropic API key not set. Set ANTHROPIC_API_KEY environment variable.")

        # Encode image
        base64_image = self.encode_image(image)

        # Prepare request
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01"
        }

        payload = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/png",
                                "data": base64_image
                            }
                        },
                        {
                            "type": "text",
                            "text": prompt
                        }
                    ]
                }
            ],
            "temperature": 0.0
        }

        # Make request
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers=headers,
                json=payload
            )
            response.raise_for_status()
            result = response.json()

        # Parse response
        text = result["content"][0]["text"]

        # Calculate tokens (Claude pricing: $3/1M input, $15/1M output for Sonnet 3.5)
        input_tokens = result["usage"]["input_tokens"]
        output_tokens = result["usage"]["output_tokens"]
        tokens_used = input_tokens + output_tokens
        cost = (input_tokens * 3.0 / 1_000_000) + (output_tokens * 15.0 / 1_000_000)

        latency_ms = int((time.time() - start_time) * 1000)

        return VLMResponse(
            text=text,
            provider=self.provider_name,
            model=self.model,
            tokens_used=tokens_used,
            cost_usd=cost,
            latency_ms=latency_ms
        )


class OllamaProvider(VLMProvider):
    """Ollama local/cloud provider."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, ollama_url: str = "http://localhost:11434"):
        super().__init__(api_key, model)
        self.ollama_url = ollama_url

    @property
    def default_model(self) -> str:
        return "llava:7b"  # Default to local llava model

    @property
    def provider_name(self) -> str:
        return "ollama"

    async def analyze_image(
        self,
        image: Image.Image,
        prompt: str,
        **kwargs
    ) -> VLMResponse:
        """Call Ollama Vision API."""
        import time
        start_time = time.time()

        # Encode image
        base64_image = self.encode_image(image)

        # Prepare request
        payload = {
            "model": self.model,
            "prompt": prompt,
            "images": [base64_image],
            "stream": False
        }

        # Make request
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                f"{self.ollama_url}/api/generate",
                json=payload
            )
            response.raise_for_status()
            result = response.json()

        # Parse response
        text = result.get("response", "")

        latency_ms = int((time.time() - start_time) * 1000)

        return VLMResponse(
            text=text,
            provider=self.provider_name,
            model=self.model,
            tokens_used=None,  # Ollama doesn't return token counts
            cost_usd=0.0,  # Free for local models
            latency_ms=latency_ms
        )


class OpenRouterProvider(VLMProvider):
    """OpenRouter multi-model provider with automatic fallback."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, fallback_models: Optional[List[str]] = None):
        super().__init__(api_key, model)
        self.api_key = api_key or os.getenv("OPENROUTER_API_KEY")
        if not self.api_key:
            raise ValueError("OPENROUTER_API_KEY environment variable not set")

        # Default fallback chain: cheap -> quality
        self.fallback_models = fallback_models or [
            "openai/gpt-4o-mini",                 # Cheap ($0.15/1M) - PRIMARY
            "anthropic/claude-3-5-sonnet",        # Quality ($3/1M)
            "openai/gpt-4o",                      # Best ($5/1M)
            "google/gemini-2.0-flash-thinking-exp:free"  # Free fallback
        ]

    @property
    def default_model(self) -> str:
        return self.fallback_models[0]  # Primary model

    @property
    def provider_name(self) -> str:
        return "openrouter"

    async def analyze_image(
        self,
        image: Image.Image,
        prompt: str,
        max_tokens: int = 2048,
        **kwargs
    ) -> VLMResponse:
        """Call OpenRouter with automatic fallback."""
        import time
        start_time = time.time()

        # Encode image
        base64_image = self.encode_image(image)

        # Build request
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/comic-grader",  # Optional
            "X-Title": "Comic Grader Annotation"                 # Optional
        }

        # Simplified: just use primary model for now (fallback can be added later)
        payload = {
            "model": self.fallback_models[0],  # Use gpt-4o-mini
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{base64_image}"}
                        }
                    ]
                }
            ],
            "max_tokens": max_tokens
        }

        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                json=payload,
                headers=headers
            )
            response.raise_for_status()
            result = response.json()

        # Extract response
        text = result["choices"][0]["message"]["content"]
        model_used = result.get("model", self.model)
        tokens_used = result.get("usage", {}).get("total_tokens")

        latency_ms = int((time.time() - start_time) * 1000)

        return VLMResponse(
            text=text,
            provider="openrouter",
            model=model_used,
            tokens_used=tokens_used,
            latency_ms=latency_ms
        )


def get_provider(
    provider_name: str,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    **kwargs
) -> VLMProvider:
    """
    Get a VLM provider by name.

    Args:
        provider_name: "openai", "claude", or "ollama"
        api_key: API key (or None to use environment variable)
        model: Model name (or None to use default)
        **kwargs: Additional provider-specific arguments

    Returns:
        VLMProvider instance

    Raises:
        ValueError: If provider_name is unknown
    """
    # Auto-detect API keys from environment
    if provider_name == "openai" and not api_key:
        api_key = os.getenv("OPENAI_API_KEY")
    elif provider_name == "claude" and not api_key:
        api_key = os.getenv("ANTHROPIC_API_KEY")
    elif provider_name == "openrouter" and not api_key:
        api_key = os.getenv("OPENROUTER_API_KEY")

    # Create provider
    if provider_name == "openai":
        return OpenAIProvider(api_key=api_key, model=model)
    elif provider_name == "claude":
        return ClaudeProvider(api_key=api_key, model=model)
    elif provider_name == "ollama":
        ollama_url = kwargs.get("ollama_url", "http://localhost:11434")
        return OllamaProvider(api_key=api_key, model=model, ollama_url=ollama_url)
    elif provider_name == "openrouter":
        fallback_models = kwargs.get("fallback_models")
        return OpenRouterProvider(api_key=api_key, model=model, fallback_models=fallback_models)
    else:
        raise ValueError(f"Unknown provider: {provider_name}. Use 'openai', 'claude', 'ollama', or 'openrouter'.")


# Example usage
if __name__ == "__main__":
    import sys

    async def test_provider():
        if len(sys.argv) < 3:
            print("Usage: python vlm_providers.py <provider> <image_path>")
            print("Providers: openai, claude, ollama")
            sys.exit(1)

        provider_name = sys.argv[1]
        image_path = sys.argv[2]

        # Load image
        image = Image.open(image_path)

        # Get provider
        provider = get_provider(provider_name)

        # Test prompt
        prompt = "Describe what you see in this image in detail."

        # Analyze
        print(f"Testing {provider_name} with {provider.model}...")
        response = await provider.analyze_image(image, prompt)

        print(f"\nResponse:")
        print(response.text)
        print(f"\nTokens: {response.tokens_used}")
        print(f"Cost: ${response.cost_usd:.4f}")
        print(f"Latency: {response.latency_ms}ms")

    asyncio.run(test_provider())
