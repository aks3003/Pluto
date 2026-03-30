"""
Mistral AI Provider.

Supports Devstral Small 2 and other Mistral models.
Free tier: ~1 req/sec rate limit.
"""

import json
import logging
import asyncio
from typing import Any

from mistralai import Mistral

from .base import AIProvider, AIResponse, ProviderCapabilities, ToolCall, UsageInfo
from .rate_limiter import TokenBucketRateLimiter

log = logging.getLogger("pluto.provider.mistral")

# Model capabilities lookup
MISTRAL_MODELS = {
    "devstral-small-latest": {
        "max_context": 128000, "max_output": 4096,
        "json_mode": True, "tools": True, "streaming": True,
        "cost_in": 0.0, "cost_out": 0.0,  # Free tier
        "rps": 1.0,
    },
    "mistral-large-latest": {
        "max_context": 128000, "max_output": 8192,
        "json_mode": True, "tools": True, "streaming": True,
        "cost_in": 0.002, "cost_out": 0.006,
        "rps": 1.0,
    },
    "codestral-latest": {
        "max_context": 256000, "max_output": 8192,
        "json_mode": True, "tools": True, "streaming": True,
        "cost_in": 0.0003, "cost_out": 0.0009,
        "rps": 1.0,
    },
}

DEFAULT_MODEL_CAPS = {
    "max_context": 32000, "max_output": 4096,
    "json_mode": True, "tools": True, "streaming": True,
    "cost_in": 0.0, "cost_out": 0.0, "rps": 1.0,
}


class MistralProvider(AIProvider):
    """Mistral AI provider using the official SDK."""

    def __init__(self, settings):
        super().__init__(settings)
        self._client = Mistral(api_key=settings.ai_api_key)
        self._model = settings.ai_model

        # Look up model capabilities
        model_info = MISTRAL_MODELS.get(self._model, DEFAULT_MODEL_CAPS)
        self._capabilities = ProviderCapabilities(
            max_context_tokens=model_info["max_context"],
            max_output_tokens=model_info["max_output"],
            supports_json_mode=model_info["json_mode"],
            supports_tool_calls=model_info["tools"],
            supports_streaming=model_info["streaming"],
            tokenizer_name="mistral",
            cost_per_1k_input=model_info["cost_in"],
            cost_per_1k_output=model_info["cost_out"],
            requests_per_second=model_info["rps"],
        )

        # Rate limiter
        self._limiter = TokenBucketRateLimiter(
            rate=model_info["rps"],
            burst=max(1, int(model_info["rps"]))
        )

        log.info(f"Mistral provider initialized: model={self._model}")

    async def chat_complete(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> AIResponse:
        """Call Mistral API with rate limiting and retry."""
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

        # Retry with exponential backoff
        last_error = None
        for attempt in range(3):
            try:
                response = await asyncio.to_thread(
                    self._client.chat.complete, **kwargs
                )

                msg = response.choices[0].message

                # Parse tool calls
                tool_calls = []
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        try:
                            args = json.loads(tc.function.arguments) if isinstance(
                                tc.function.arguments, str
                            ) else tc.function.arguments or {}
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

                # Don't retry client errors (bad request, auth)
                if any(code in error_str for code in ("400", "401", "403", "404")):
                    log.error(f"Mistral client error (no retry): {e}")
                    raise

                # Retry on rate limit / server errors
                wait = min(2 ** attempt + (asyncio.get_event_loop().time() % 1), 30)
                log.warning(f"Mistral API error (attempt {attempt+1}/3, retry in {wait:.1f}s): {e}")
                await asyncio.sleep(wait)

        raise last_error or Exception("Mistral API failed after 3 retries")

    async def health_check(self) -> bool:
        """Quick API reachability test."""
        try:
            response = await asyncio.to_thread(
                self._client.chat.complete,
                model=self._model,
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=5,
            )
            return bool(response.choices)
        except Exception as e:
            log.error(f"Mistral health check failed: {e}")
            return False
