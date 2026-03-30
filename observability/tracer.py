"""
Observability Tracer — Structured spans + cost tracking.

Every user request = trace. Every tool call / LLM call = span.
Spans track: name, duration, tokens, cost, success.
Persisted to SQLite for dashboard display.
"""

import time
import uuid
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("pluto.observability")


@dataclass
class Span:
    """A single operation within a trace."""
    trace_id: str
    span_id: str
    parent_span_id: str = ""
    name: str = ""           # "llm:chat_complete", "tool:read_file"
    started_at: float = 0.0
    duration_ms: float = 0.0
    tokens_input: int = 0
    tokens_output: int = 0
    cost_usd: float = 0.0
    success: bool = True
    metadata: dict = field(default_factory=dict)


class Tracer:
    """
    Request-scoped tracer for observability.
    
    Usage:
        tracer = Tracer(store)
        trace_id = tracer.start_trace()
        
        async with tracer.span("llm:chat_complete", trace_id) as span:
            response = await provider.chat_complete(...)
            span.tokens_input = response.usage.prompt_tokens
            span.tokens_output = response.usage.completion_tokens
    """

    def __init__(self, store):
        self._store = store
        self._daily_tokens = 0
        self._daily_cost = 0.0

    def start_trace(self) -> str:
        """Start a new trace. Returns trace_id."""
        return str(uuid.uuid4())

    @asynccontextmanager
    async def span(self, name: str, trace_id: str,
                   parent_span_id: str = ""):
        """
        Context manager for a timed span.
        Automatically records duration and persists to DB.
        """
        s = Span(
            trace_id=trace_id,
            span_id=str(uuid.uuid4()),
            parent_span_id=parent_span_id,
            name=name,
            started_at=time.time(),
        )

        try:
            yield s
            s.success = True
        except Exception as e:
            s.success = False
            s.metadata["error"] = str(e)[:500]
            raise
        finally:
            s.duration_ms = (time.time() - s.started_at) * 1000

            # Update daily counters
            self._daily_tokens += s.tokens_input + s.tokens_output
            self._daily_cost += s.cost_usd

            # Persist to DB
            try:
                import json
                from datetime import datetime
                await self._store.insert_trace(
                    trace_id=s.trace_id,
                    span_id=s.span_id,
                    parent_span_id=s.parent_span_id,
                    name=s.name,
                    started_at=datetime.fromtimestamp(s.started_at).isoformat(),
                    duration_ms=s.duration_ms,
                    tokens_in=s.tokens_input,
                    tokens_out=s.tokens_output,
                    cost_usd=s.cost_usd,
                    success=s.success,
                    metadata=json.dumps(s.metadata),
                )
            except Exception as e:
                log.warning(f"Failed to persist span: {e}")

    @property
    def daily_tokens(self) -> int:
        return self._daily_tokens

    @property
    def daily_cost(self) -> float:
        return round(self._daily_cost, 6)

    def check_budget(self, budget_limit: int) -> tuple[bool, str]:
        """
        Check if daily token budget is exceeded.
        Returns (is_ok, message).
        """
        if budget_limit <= 0:  # 0 = unlimited
            return True, ""

        if self._daily_tokens >= budget_limit:
            return False, (
                f"💰 Daily budget exhausted! "
                f"Used {self._daily_tokens:,} tokens (limit: {budget_limit:,}). "
                f"Estimated cost: ${self._daily_cost:.4f}. "
                f"Resets at midnight."
            )

        remaining = budget_limit - self._daily_tokens
        if remaining < budget_limit * 0.1:
            # Warning at 90% usage
            return True, (
                f"⚠️ Budget warning: {self._daily_tokens:,}/{budget_limit:,} tokens used "
                f"({remaining:,} remaining)"
            )

        return True, ""

    async def load_daily_usage(self):
        """Load today's usage from DB (for restart recovery)."""
        try:
            self._daily_tokens = await self._store.get_daily_token_usage()
            log.info(f"Loaded daily token usage: {self._daily_tokens:,}")
        except Exception as e:
            log.warning(f"Could not load daily usage: {e}")
