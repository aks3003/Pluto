"""
Ollama Provider — Local LLMs.

Connects to a local Ollama instance (http://localhost:11434).
No API key, no cost, fully offline.
"""

import json
import logging
import asyncio
from typing import Any

import httpx

from .base import AIProvider, AIResponse, ProviderCapabilities, ToolCall, UsageInfo

log = logging.getLogger("pluto.provider.ollama")

# Ollama model context sizes (common models)
OLLAMA_MODELS = {
    "qwen2.5-coder:32b": {"max_context": 32768, "tools": True},
    "qwen2.5-coder:14b": {"max_context": 32768, "tools": True},
    "qwen2.5-coder:7b": {"max_context": 32768, "tools": True},
    "llama3.3:70b": {"max_context": 131072, "tools": True},
    "deepseek-coder-v2:16b": {"max_context": 128000, "tools": True},
    "codellama:34b": {"max_context": 16384, "tools": False},
    "mistral:7b": {"max_context": 32768, "tools": True},
}

DEFAULT_CAPS = {"max_context": 8192, "tools": False}


class OllamaProvider(AIProvider):
    """Ollama local LLM provider using HTTP API."""

    def __init__(self, settings):
        super().__init__(settings)

        self._base_url = settings.ai_base_url or "http://localhost:11434"
        self._model = settings.ai_model

        # Look up model capabilities
        model_info = OLLAMA_MODELS.get(self._model, DEFAULT_CAPS)
        self._capabilities = ProviderCapabilities(
            max_context_tokens=model_info["max_context"],
            max_output_tokens=4096,
            supports_json_mode=True,  # Ollama supports format: json
            supports_tool_calls=model_info["tools"],
            supports_streaming=True,
            tokenizer_name="approximate",  # No standard tokenizer for local models
            cost_per_1k_input=0.0,
            cost_per_1k_output=0.0,
            requests_per_second=10.0,  # Local = no external rate limit
        )

        # httpx client with timeout
        self._http = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(120.0, connect=10.0)
        )

        log.info(f"Ollama provider initialized: {self._base_url}, model={self._model}")

    async def chat_complete(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> AIResponse:
        """Call Ollama /api/chat endpoint."""

        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": False,
            "options": {
                "num_predict": max_tokens or self._capabilities.max_output_tokens,
            }
        }

        if tools and self._capabilities.supports_tool_calls:
            payload["tools"] = tools

        if json_mode:
            payload["format"] = "json"

        last_error = None
        for attempt in range(3):
            try:
                resp = await self._http.post("/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()

                # Parse content
                msg = data.get("message", {})
                content = msg.get("content", "")

                # Parse tool calls (Ollama format)
                tool_calls = []
                for tc in msg.get("tool_calls", []):
                    func = tc.get("function", {})
                    tool_calls.append(ToolCall(
                        id=tc.get("id", f"call_{len(tool_calls)}"),
                        name=func.get("name", ""),
                        arguments=func.get("arguments", {})
                    ))

                # Parse usage
                usage_data = data.get("usage", data)
                usage = UsageInfo(
                    prompt_tokens=usage_data.get("prompt_eval_count", 0),
                    completion_tokens=usage_data.get("eval_count", 0),
                    total_tokens=(
                        usage_data.get("prompt_eval_count", 0) +
                        usage_data.get("eval_count", 0)
                    ),
                )

                return AIResponse(
                    content=content,
                    tool_calls=tool_calls,
                    usage=usage,
                    raw=data,
                )

            except httpx.ConnectError as e:
                log.error(f"Cannot connect to Ollama at {self._base_url}: {e}")
                log.error("Is Ollama running? Start with: ollama serve")
                raise ConnectionError(
                    f"Cannot connect to Ollama at {self._base_url}. "
                    f"Is Ollama running? Start with: ollama serve"
                ) from e

            except Exception as e:
                last_error = e
                wait = min(2 ** attempt, 10)
                log.warning(f"Ollama error (attempt {attempt+1}/3, retry in {wait}s): {e}")
                await asyncio.sleep(wait)

        raise last_error or Exception("Ollama failed after 3 retries")

    async def health_check(self) -> bool:
        """Check Ollama is running and model is available."""
        try:
            # Check server
            resp = await self._http.get("/api/tags")
            if resp.status_code != 200:
                return False

            # Check model exists
            models = resp.json().get("models", [])
            model_names = [m.get("name", "") for m in models]

            if not any(self._model in name for name in model_names):
                log.warning(
                    f"Model '{self._model}' not found in Ollama. "
                    f"Available: {model_names}. Pull with: ollama pull {self._model}"
                )
                return False

            return True

        except Exception as e:
            log.error(f"Ollama health check failed: {e}")
            return False

    async def close(self):
        """Close HTTP client."""
        await self._http.aclose()
