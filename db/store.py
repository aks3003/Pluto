"""
Pluto Database — Unified SQLite Store.

Production-grade SQLite with:
- WAL mode for concurrent reads + single writer
- Schema versioning with auto-migration
- Connection pooling via aiosqlite
- All tables: symbols, file_hashes, edges, embeddings, events, messages, tasks, traces
"""

import os
import sqlite3
import aiosqlite
import asyncio
import logging
from pathlib import Path
from typing import Optional, Any

log = logging.getLogger("pluto.db")

SCHEMA_VERSION = 1

SCHEMA_SQL = """
-- ─── Schema Version ────────────────────────────────────────
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- ─── AST Index (context/indexer.py writes here) ────────────
CREATE TABLE IF NOT EXISTS file_hashes (
    path       TEXT PRIMARY KEY,
    hash       TEXT NOT NULL,
    indexed_at TEXT NOT NULL,
    language   TEXT DEFAULT '',
    line_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS symbols (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path  TEXT NOT NULL,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL,          -- 'function', 'class', 'method', 'import', 'variable'
    signature  TEXT DEFAULT '',        -- full signature e.g. "def login(req, res)"
    line_start INTEGER DEFAULT 0,
    line_end   INTEGER DEFAULT 0,
    parent     TEXT DEFAULT '',        -- parent class/module name
    extra_json TEXT DEFAULT '{}',      -- additional metadata as JSON
    FOREIGN KEY (file_path) REFERENCES file_hashes(path) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_path);
CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
CREATE INDEX IF NOT EXISTS idx_symbols_kind ON symbols(kind);

-- ─── Dependency Graph (context/graph.py writes here) ───────
CREATE TABLE IF NOT EXISTS edges (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    from_file TEXT NOT NULL,
    from_name TEXT DEFAULT '',         -- specific symbol name (empty = file-level)
    to_file   TEXT NOT NULL,
    to_name   TEXT DEFAULT '',
    edge_type TEXT NOT NULL,           -- 'import', 'call', 'inherit'
    UNIQUE(from_file, from_name, to_file, to_name, edge_type)
);
CREATE INDEX IF NOT EXISTS idx_edges_from ON edges(from_file);
CREATE INDEX IF NOT EXISTS idx_edges_to ON edges(to_file);

-- ─── Embeddings (context/retriever.py writes here) ─────────
CREATE TABLE IF NOT EXISTS embeddings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path  TEXT NOT NULL,
    chunk_text TEXT NOT NULL,
    line_start INTEGER DEFAULT 0,
    line_end   INTEGER DEFAULT 0,
    vector     BLOB NOT NULL,          -- serialized float32 array
    FOREIGN KEY (file_path) REFERENCES file_hashes(path) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_embeddings_file ON embeddings(file_path);

-- ─── Analytics Events ──────────────────────────────────────
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT DEFAULT (datetime('now')),
    event_type TEXT NOT NULL,
    name       TEXT DEFAULT '',
    detail     TEXT DEFAULT '',
    success    INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type);

-- ─── Chat Messages ─────────────────────────────────────────
CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT DEFAULT (datetime('now')),
    user_id         TEXT NOT NULL,
    user_name       TEXT DEFAULT '',
    message         TEXT NOT NULL,
    response_time_ms INTEGER DEFAULT 0,
    tokens_input    INTEGER DEFAULT 0,
    tokens_output   INTEGER DEFAULT 0,
    provider        TEXT DEFAULT '',
    model           TEXT DEFAULT ''
);

-- ─── Task Approval Queue ───────────────────────────────────
CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,   -- UUID
    created_at      TEXT DEFAULT (datetime('now')),
    updated_at      TEXT DEFAULT (datetime('now')),
    user_id         TEXT NOT NULL,
    description     TEXT NOT NULL,
    status          TEXT DEFAULT 'pending',  -- pending, planning, approved, executing, completed, failed, rolled_back
    plan_json       TEXT DEFAULT '[]',       -- JSON array of plan steps
    checkpoint_tag  TEXT DEFAULT '',         -- git tag for rollback
    current_step    INTEGER DEFAULT 0,
    error           TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);

-- ─── Observability Traces ──────────────────────────────────
CREATE TABLE IF NOT EXISTS traces (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id        TEXT NOT NULL,      -- UUID per user request
    span_id         TEXT NOT NULL,
    parent_span_id  TEXT DEFAULT '',
    name            TEXT NOT NULL,      -- "llm:chat_complete", "tool:read_file"
    started_at      TEXT NOT NULL,
    duration_ms     REAL DEFAULT 0,
    tokens_input    INTEGER DEFAULT 0,
    tokens_output   INTEGER DEFAULT 0,
    cost_usd        REAL DEFAULT 0,
    success         INTEGER DEFAULT 1,
    metadata_json   TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_traces_trace ON traces(trace_id);

-- ─── Server PID Registry ───────────────────────────────────
CREATE TABLE IF NOT EXISTS servers (
    name       TEXT PRIMARY KEY,
    pid        INTEGER NOT NULL,
    command    TEXT NOT NULL,
    cwd        TEXT DEFAULT '',
    started_at TEXT DEFAULT (datetime('now')),
    log_file   TEXT DEFAULT ''
);
"""


class Store:
    """
    Unified async SQLite store.
    
    Usage:
        store = Store(db_path)
        await store.connect()
        # ... use store ...
        await store.close()
    """

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        """Open connection with production settings."""
        # Ensure directory exists
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        self._conn = await aiosqlite.connect(self.db_path)

        # Production pragmas
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.execute("PRAGMA synchronous=NORMAL")  # Safe with WAL
        await self._conn.execute("PRAGMA cache_size=-64000")   # 64MB cache

        # Run schema
        await self._conn.executescript(SCHEMA_SQL)
        await self._conn.commit()

        # Check/set schema version
        await self._ensure_schema_version()

        log.info(f"Database connected: {self.db_path} (WAL mode)")

    async def _ensure_schema_version(self) -> None:
        """Check and migrate schema if needed."""
        cursor = await self._conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        )
        row = await cursor.fetchone()

        if row is None:
            # First run — set version
            await self._conn.execute(
                "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),)
            )
            await self._conn.commit()
        else:
            current = int(row[0])
            if current < SCHEMA_VERSION:
                await self._migrate(current, SCHEMA_VERSION)

    async def _migrate(self, from_version: int, to_version: int) -> None:
        """Run migrations between schema versions."""
        log.info(f"Migrating database from v{from_version} to v{to_version}")
        # Future migrations go here:
        # if from_version < 2: await self._migrate_v1_to_v2()
        # if from_version < 3: await self._migrate_v2_to_v3()
        await self._conn.execute(
            "UPDATE meta SET value=? WHERE key='schema_version'",
            (str(to_version),)
        )
        await self._conn.commit()

    async def close(self) -> None:
        """Close database connection."""
        if self._conn:
            await self._conn.close()
            self._conn = None
            log.info("Database closed")

    # ─── Write Operations (locked) ──────────────────────────────

    async def execute_write(self, sql: str, params: tuple = ()) -> int:
        """Execute a write query with the write lock. Returns lastrowid."""
        async with self._write_lock:
            cursor = await self._conn.execute(sql, params)
            await self._conn.commit()
            return cursor.lastrowid

    async def execute_many(self, sql: str, params_list: list[tuple]) -> None:
        """Execute many write queries atomically."""
        async with self._write_lock:
            await self._conn.executemany(sql, params_list)
            await self._conn.commit()

    # ─── Read Operations (no lock needed — WAL allows concurrent reads) ─────

    async def fetch_one(self, sql: str, params: tuple = ()) -> Optional[tuple]:
        """Fetch a single row."""
        cursor = await self._conn.execute(sql, params)
        return await cursor.fetchone()

    async def fetch_all(self, sql: str, params: tuple = ()) -> list[tuple]:
        """Fetch all rows."""
        cursor = await self._conn.execute(sql, params)
        return await cursor.fetchall()

    async def fetch_val(self, sql: str, params: tuple = ()) -> Any:
        """Fetch a single value."""
        row = await self.fetch_one(sql, params)
        return row[0] if row else None

    # ─── Convenience: Events ────────────────────────────────────

    async def log_event(self, event_type: str, name: str = "",
                        detail: str = "", success: bool = True) -> None:
        """Log an analytics event."""
        await self.execute_write(
            "INSERT INTO events (event_type, name, detail, success) VALUES (?,?,?,?)",
            (event_type, name, detail[:2000], 1 if success else 0)
        )

    async def log_message(self, user_id: str, user_name: str, message: str,
                          response_time_ms: int, tokens_in: int = 0,
                          tokens_out: int = 0, provider: str = "",
                          model: str = "") -> None:
        """Log a chat message with metrics."""
        await self.execute_write(
            "INSERT INTO messages (user_id, user_name, message, response_time_ms, "
            "tokens_input, tokens_output, provider, model) VALUES (?,?,?,?,?,?,?,?)",
            (user_id, user_name, message[:2000], response_time_ms,
             tokens_in, tokens_out, provider, model)
        )

    # ─── Convenience: Index ─────────────────────────────────────

    async def get_file_hash(self, path: str) -> Optional[str]:
        """Get stored hash for a file (for incremental indexing)."""
        return await self.fetch_val(
            "SELECT hash FROM file_hashes WHERE path=?", (path,)
        )

    async def upsert_file_hash(self, path: str, file_hash: str,
                                language: str, line_count: int) -> None:
        """Insert or update file hash."""
        await self.execute_write(
            "INSERT OR REPLACE INTO file_hashes (path, hash, indexed_at, language, line_count) "
            "VALUES (?, ?, datetime('now'), ?, ?)",
            (path, file_hash, language, line_count)
        )

    async def delete_file_data(self, path: str) -> None:
        """Remove all index data for a file (cascade deletes symbols + embeddings)."""
        async with self._write_lock:
            await self._conn.execute("DELETE FROM file_hashes WHERE path=?", (path,))
            await self._conn.execute("DELETE FROM edges WHERE from_file=? OR to_file=?", (path, path))
            await self._conn.commit()

    async def clear_symbols(self, file_path: str) -> None:
        """Clear symbols for a file before re-indexing."""
        await self.execute_write(
            "DELETE FROM symbols WHERE file_path=?", (file_path,)
        )

    async def insert_symbol(self, file_path: str, name: str, kind: str,
                            signature: str = "", line_start: int = 0,
                            line_end: int = 0, parent: str = "",
                            extra_json: str = "{}") -> None:
        """Insert a symbol into the index."""
        await self.execute_write(
            "INSERT INTO symbols (file_path, name, kind, signature, line_start, line_end, parent, extra_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (file_path, name, kind, signature, line_start, line_end, parent, extra_json)
        )

    # ─── Convenience: Tasks ─────────────────────────────────────

    async def get_task(self, task_id: str) -> Optional[tuple]:
        """Get a task by ID."""
        return await self.fetch_one("SELECT * FROM tasks WHERE id=?", (task_id,))

    async def get_pending_tasks(self) -> list[tuple]:
        """Get tasks that were interrupted (executing when process died)."""
        return await self.fetch_all(
            "SELECT * FROM tasks WHERE status IN ('executing', 'approved')"
        )

    # ─── Convenience: Traces ────────────────────────────────────

    async def insert_trace(self, trace_id: str, span_id: str, name: str,
                           started_at: str, duration_ms: float = 0,
                           parent_span_id: str = "", tokens_in: int = 0,
                           tokens_out: int = 0, cost_usd: float = 0,
                           success: bool = True, metadata: str = "{}") -> None:
        """Insert a trace span."""
        await self.execute_write(
            "INSERT INTO traces (trace_id, span_id, parent_span_id, name, started_at, "
            "duration_ms, tokens_input, tokens_output, cost_usd, success, metadata_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (trace_id, span_id, parent_span_id, name, started_at,
             duration_ms, tokens_in, tokens_out, cost_usd,
             1 if success else 0, metadata)
        )

    async def get_daily_token_usage(self) -> int:
        """Get total tokens used today."""
        result = await self.fetch_val(
            "SELECT COALESCE(SUM(tokens_input + tokens_output), 0) "
            "FROM traces WHERE date(started_at) = date('now')"
        )
        return int(result) if result else 0

    # ─── Server Registry ────────────────────────────────────────

    async def register_server(self, name: str, pid: int, command: str,
                              cwd: str = "", log_file: str = "") -> None:
        """Register a running server for orphan cleanup."""
        await self.execute_write(
            "INSERT OR REPLACE INTO servers (name, pid, command, cwd, started_at, log_file) "
            "VALUES (?, ?, ?, ?, datetime('now'), ?)",
            (name, pid, command, cwd, log_file)
        )

    async def unregister_server(self, name: str) -> None:
        """Remove a server from the registry."""
        await self.execute_write("DELETE FROM servers WHERE name=?", (name,))

    async def get_all_servers(self) -> list[tuple]:
        """Get all registered servers (for orphan cleanup on startup)."""
        return await self.fetch_all("SELECT name, pid, command, cwd, started_at, log_file FROM servers")
