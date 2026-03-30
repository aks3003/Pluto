"""
FastAPI Server — SSE live feed + analytics endpoints.

Features:
- Server-Sent Events for real-time dashboard updates
- Analytics API endpoints
- CORS for local dashboard
"""

import json
import asyncio
import logging
from datetime import datetime
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware

log = logging.getLogger("pluto.api")

# Event queue for SSE
_event_queue: asyncio.Queue = asyncio.Queue(maxsize=100)


def create_app(store, settings) -> FastAPI:
    """Create the FastAPI application."""

    app = FastAPI(title="Pluto Agent API", version="2.0")

    # CORS for dashboard — restricted to localhost only
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:7777",
            "http://localhost:7777",
        ],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/")
    async def root():
        return {"status": "ok", "agent": "Pluto v2"}

    @app.get("/api/health")
    async def health():
        return {"status": "healthy", "timestamp": datetime.now().isoformat()}

    @app.get("/api/analytics")
    async def analytics():
        """Get today's analytics."""
        try:
            messages = await store.fetch_val(
                "SELECT COUNT(*) FROM messages WHERE date(ts)=date('now')"
            ) or 0
            tokens = await store.get_daily_token_usage()
            events = await store.fetch_val(
                "SELECT COUNT(*) FROM events WHERE date(ts)=date('now')"
            ) or 0
            avg_response = await store.fetch_val(
                "SELECT AVG(response_time_ms) FROM messages WHERE date(ts)=date('now')"
            ) or 0

            # Recent events
            recent = await store.fetch_all(
                "SELECT ts, event_type, name, detail, success "
                "FROM events ORDER BY id DESC LIMIT 20"
            )

            return {
                "messages_today": messages,
                "tokens_today": tokens,
                "events_today": events,
                "avg_response_ms": int(avg_response),
                "recent_events": [
                    {
                        "ts": r[0], "type": r[1], "name": r[2],
                        "detail": r[3], "success": bool(r[4])
                    }
                    for r in recent
                ]
            }
        except Exception as e:
            return {"error": str(e)}

    @app.get("/api/traces/{trace_id}")
    async def get_trace(trace_id: str):
        """Get all spans for a trace."""
        spans = await store.fetch_all(
            "SELECT span_id, parent_span_id, name, started_at, duration_ms, "
            "tokens_input, tokens_output, cost_usd, success, metadata_json "
            "FROM traces WHERE trace_id=? ORDER BY started_at",
            (trace_id,)
        )
        return {
            "trace_id": trace_id,
            "spans": [
                {
                    "span_id": s[0], "parent": s[1], "name": s[2],
                    "started_at": s[3], "duration_ms": s[4],
                    "tokens_in": s[5], "tokens_out": s[6],
                    "cost_usd": s[7], "success": bool(s[8]),
                    "metadata": json.loads(s[9]) if s[9] else {},
                }
                for s in spans
            ]
        }

    @app.get("/api/stream")
    async def event_stream(request: Request):
        """Server-Sent Events stream for real-time dashboard."""
        async def generate() -> AsyncGenerator[str, None]:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(
                        _event_queue.get(), timeout=30
                    )
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    # Send keepalive
                    yield f"data: {json.dumps({'type': 'keepalive'})}\n\n"

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            }
        )

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard():
        """Serve the dashboard HTML."""
        from pathlib import Path
        # Look in Pluto source directory first (where this file lives)
        dashboard_path = Path(__file__).parent.parent / "dashboard.html"
        if not dashboard_path.exists():
            # Fallback: look in project root
            dashboard_path = Path(settings.project_root) / "dashboard.html"
        if dashboard_path.exists():
            return HTMLResponse(dashboard_path.read_text())
        return HTMLResponse("<h1>Dashboard not found</h1>")

    return app


async def push_event(event_type: str, data: dict) -> None:
    """Push an event to the SSE stream."""
    event = {
        "type": event_type,
        "timestamp": datetime.now().isoformat(),
        **data,
    }
    try:
        _event_queue.put_nowait(event)
    except asyncio.QueueFull:
        # Drop oldest event
        try:
            _event_queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
        _event_queue.put_nowait(event)
