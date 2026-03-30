"""
OpenAI-Compatible Provider.

One provider covers: OpenAI, Groq, DeepSeek, OpenRouter, Together AI,
and any other service with an OpenAI-compatible API.

Just change AI_BASE_URL and AI_MODEL.
"""

import json
import logging
import asyncio
from typing import Any

from openai import AsyncOpenAI

from .base import AIProvider, AIResponse, ProviderCapabilities, ToolCall, UsageInfo
from .rate_limiter import TokenBucketRateLimiter

log = logging.getLogger("pluto.provider.openai")

# Known provider presets (base_url → capabilities)
KNOWN_PROVIDERS = {
    "api.openai.com": {
        "rps": 3.0, "cost_in": 0.0025, "cost_out": 0.01,
        "max_context": 128000, "json_mode": True,
    },
    "api.groq.com": {
        "rps": 0.5, "cost_in": 0.0, "cost_out": 0.0,  # Free tier
        "max_context": 131072, "json_mode": True,
    },
    "api.deepseek.com": {
        "rps": 2.0, "cost_in": 0.00014, "cost_out": 0.00028,
        "max_context": 128000, "json_mode": True,
    },
    "openrouter.ai": {
        "rps": 1.0, "cost_in": 0.0, "cost_out": 0.0,  # Varies by model
        "max_context": 128000, "json_mode": True,
    },
}


class OpenAIProvider(AIProvider):
    """OpenAI-compatible provider (covers 5+ services)."""

    def __init__(self, settings):
        super().__init__(settings)

        base_url = settings.ai_base_url or "https://api.openai.com/v1"
        self._client = AsyncOpenAI(
            api_key=settings.ai_api_key,
            base_url=base_url,
        )
        self._model = settings.ai_model

        # Detect provider from base URL
        preset = {}
        for domain, info in KNOWN_PROVIDERS.items():
            if domain in base_url:
                preset = info
                break

        self._capabilities = ProviderCapabilities(
            max_context_tokens=preset.get("max_context", 128000),
            max_output_tokens=4096,
            supports_json_mode=preset.get("json_mode", True),
            supports_tool_calls=True,
            supports_streaming=True,
            tokenizer_name="tiktoken:gpt-4o",
            cost_per_1k_input=preset.get("cost_in", 0.0),
            cost_per_1k_output=preset.get("cost_out", 0.0),
            requests_per_second=preset.get("rps", 1.0),
        )

        self._limiter = TokenBucketRateLimiter(
            rate=self._capabilities.requests_per_second,
            burst=max(1, int(self._capabilities.requests_per_second * 2))
        )

        provider_name = "unknown"
        for domain in KNOWN_PROVIDERS:
            if domain in base_url:
                provider_name = domain.split(".")[1] if "." in domain else domain
                break

        log.info(f"OpenAI-compat provider initialized: {provider_name}, model={self._model}")

    async def chat_complete(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> AIResponse:
        """Call OpenAI-compatible API with rate limiting and retry."""
        await self._limiter.acquire()

        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "max_tokens": max_tokens or self._capabilities.max_output_tokens,
        }

        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        if json_mode and self._capabilities.supports_json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        last_error = None
        for attempt in range(3):
            try:
                response = await self._client.chat.completions.create(**kwargs)
                msg = response.choices[0].message

                # Parse tool calls
                tool_calls = []
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        try:
                            args = json.loads(tc.function.arguments) if tc.function.arguments else {}
                        except (json.JSONDecodeError, TypeError):
                            args = {}

                        tool_calls.append(ToolCall(
                            id=tc.id,
                            name=tc.function.name,
                            arguments=args
                        ))

                # Parse usage
                usage = UsageInfo()
                if response.usage:
                    usage = UsageInfo(
                        prompt_tokens=response.usage.prompt_tokens or 0,
                        completion_tokens=response.usage.completion_tokens or 0,
                        total_tokens=response.usage.total_tokens or 0,
                    )

                return AIResponse(
                    content=msg.content or "",
                    tool_calls=tool_calls,
                    usage=usage,
                    raw=response,
                )

            except Exception as e:
                last_error = e
                error_str = str(e).lower()

                # Don't retry client errors
                if any(code in error_str for code in ("400", "401", "403", "404")):
                    log.error(f"OpenAI client error (no retry): {e}")
                    raise

                wait = min(2 ** attempt + (asyncio.get_event_loop().time() % 1), 30)
                log.warning(f"OpenAI API error (attempt {attempt+1}/3, retry in {wait:.1f}s): {e}")
                await asyncio.sleep(wait)

        raise last_error or Exception("OpenAI-compat API failed after 3 retries")

    async def health_check(self) -> bool:
        """Quick API test."""
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=5,
            )
            return bool(response.choices)
        except Exception as e:
            log.error(f"OpenAI health check failed: {e}")
            return False
