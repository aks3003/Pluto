"""
Tool Registry — Phase-filtered tool schemas + dispatch.

Instead of sending 15+ tools to the LLM on every call,
we filter by phase:
- Plan mode: read-only tools (5-6 tools)
- Act mode: read + write tools (8-10 tools)
- Execute mode: all tools including commands (12-15 tools)

This reduces token usage and prevents the LLM from
calling write tools during analysis.
"""

import json
import logging
from typing import Any, Callable

log = logging.getLogger("pluto.tools.registry")


# Tool phase tags
PHASE_READ = "read"       # Safe: read_file, list_files, search, git_status
PHASE_WRITE = "write"     # Mutating: write_file, edit_file
PHASE_EXECUTE = "execute"  # Dangerous: run_command, start_server, git_commit


class ToolDefinition:
    """A registered tool with its schema, handler, and phase."""

    def __init__(self, name: str, description: str, parameters: dict,
                 handler: Callable, phase: str = PHASE_READ):
        self.name = name
        self.description = description
        self.parameters = parameters
        self.handler = handler
        self.phase = phase

    def to_schema(self) -> dict:
        """Convert to OpenAI-compatible tool schema."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            }
        }


class ToolRegistry:
    """
    Central registry for all tools.
    
    Usage:
        registry = ToolRegistry()
        registry.register(tool_def)
        
        # Get only read tools for plan mode
        schemas = registry.get_schemas(phases=["read"])
        
        # Execute a tool
        result = await registry.execute("read_file", {"path": "src/app.py"})
    """

    def __init__(self):
        self._tools: dict[str, ToolDefinition] = {}

    def register(self, tool: ToolDefinition) -> None:
        """Register a tool."""
        self._tools[tool.name] = tool
        log.debug(f"Registered tool: {tool.name} (phase={tool.phase})")

    def get_schemas(self, phases: list[str] | None = None) -> list[dict]:
        """
        Get tool schemas filtered by phase.
        None = all tools.
        """
        tools = self._tools.values()
        if phases:
            tools = [t for t in tools if t.phase in phases]

        return [t.to_schema() for t in tools]

    async def execute(self, name: str, arguments: dict[str, Any]) -> str:
        """
        Execute a tool by name with given arguments.
        Returns result string.
        """
        tool = self._tools.get(name)
        if not tool:
            return f"❌ Unknown tool: {name}"

        try:
            # Check if handler is async
            import asyncio
            result = tool.handler(**arguments)
            if asyncio.iscoroutine(result):
                result = await result
            return str(result)
        except TypeError as e:
            return f"❌ Tool argument error: {e}"
        except Exception as e:
            return f"❌ Tool error ({name}): {e}"

    def get_tool_names(self, phases: list[str] | None = None) -> list[str]:
        """Get tool names filtered by phase."""
        if phases:
            return [name for name, t in self._tools.items() if t.phase in phases]
        return list(self._tools.keys())


def build_registry(sandbox, store, secrets_scanner=None) -> ToolRegistry:
    """
    Build the complete tool registry with all tools wired up.
    This is where dependency injection happens.
    """
    from . import file_ops, command_ops, server_ops, git_ops

    registry = ToolRegistry()

    # ── Read Tools ──────────────────────────────────────────────

    registry.register(ToolDefinition(
        name="read_file",
        description="Read contents of a file with line numbers. Use relative paths from project root.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path (relative to project root)"},
                "line_start": {"type": "integer", "description": "Start line (1-indexed, optional)"},
                "line_end": {"type": "integer", "description": "End line (1-indexed, optional)"},
            },
            "required": ["path"]
        },
        handler=lambda path, line_start=0, line_end=0: file_ops.tool_read_file(
            path, sandbox, secrets_scanner, line_start, line_end
        ),
        phase=PHASE_READ,
    ))

    registry.register(ToolDefinition(
        name="list_files",
        description="List files in a directory as a tree. Respects .plutoignore.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path (default: project root)"},
                "pattern": {"type": "string", "description": "Optional glob pattern e.g. '**/*.py'"},
            },
            "required": []
        },
        handler=lambda path="", pattern="": file_ops.tool_list_files(
            path, sandbox, pattern
        ),
        phase=PHASE_READ,
    ))

    registry.register(ToolDefinition(
        name="search_in_files",
        description="Search for a string across project files. Case-insensitive.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search string"},
                "path": {"type": "string", "description": "Subdirectory to search in (optional)"},
                "file_pattern": {"type": "string", "description": "Glob filter e.g. '**/*.py'"},
            },
            "required": ["query"]
        },
        handler=lambda query, path="", file_pattern="": file_ops.tool_search_in_files(
            query, sandbox, path, file_pattern
        ),
        phase=PHASE_READ,
    ))

    registry.register(ToolDefinition(
        name="git_status",
        description="Show git status — modified, added, deleted files.",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda: git_ops.tool_git_status(sandbox),
        phase=PHASE_READ,
    ))

    registry.register(ToolDefinition(
        name="git_diff",
        description="Show git diff. Optionally for a specific file.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Specific file to diff (optional)"},
            },
            "required": []
        },
        handler=lambda path="": git_ops.tool_git_diff(sandbox, path),
        phase=PHASE_READ,
    ))

    registry.register(ToolDefinition(
        name="list_servers",
        description="List all running/stopped background processes with status.",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda: server_ops.tool_list_servers(),
        phase=PHASE_READ,
    ))

    registry.register(ToolDefinition(
        name="server_logs",
        description="Get last N lines from a server's log file.",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Server name"},
                "lines": {"type": "integer", "description": "Number of lines (default 30)"},
            },
            "required": ["name"]
        },
        handler=lambda name, lines=30: server_ops.tool_server_logs(name, lines),
        phase=PHASE_READ,
    ))

    # ── Write Tools ─────────────────────────────────────────────

    registry.register(ToolDefinition(
        name="write_file",
        description="Write/create a file with full content. Uses atomic write (temp → verify → rename).",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "content": {"type": "string", "description": "Full file content"},
            },
            "required": ["path", "content"]
        },
        handler=lambda path, content: file_ops.tool_write_file(
            path, content, sandbox, secrets_scanner
        ),
        phase=PHASE_WRITE,
    ))

    registry.register(ToolDefinition(
        name="edit_file",
        description="Find and replace a specific string in a file (exactly 1 match required).",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "old_str": {"type": "string", "description": "Exact text to find (must match exactly once)"},
                "new_str": {"type": "string", "description": "Replacement text"},
            },
            "required": ["path", "old_str", "new_str"]
        },
        handler=lambda path, old_str, new_str: file_ops.tool_edit_file(
            path, old_str, new_str, sandbox, secrets_scanner
        ),
        phase=PHASE_WRITE,
    ))

    registry.register(ToolDefinition(
        name="append_to_file",
        description="Append content to the end of a file. Use this to add text at the end without replacing anything.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "content": {"type": "string", "description": "Content to append"},
            },
            "required": ["path", "content"]
        },
        handler=lambda path, content: file_ops.tool_append_to_file(
            path, content, sandbox, secrets_scanner
        ),
        phase=PHASE_WRITE,
    ))

    # ── Execute Tools ───────────────────────────────────────────

    registry.register(ToolDefinition(
        name="run_command",
        description="Run a shell command. Returns stdout/stderr. Use for git, npm, pip, tests, etc.",
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Command to run"},
                "cwd": {"type": "string", "description": "Working directory (optional)"},
                "timeout": {"type": "integer", "description": "Timeout in seconds (default 120)"},
            },
            "required": ["command"]
        },
        handler=lambda command, cwd="", timeout=120: command_ops.tool_run_command(
            command, sandbox, cwd, timeout
        ),
        phase=PHASE_EXECUTE,
    ))

    registry.register(ToolDefinition(
        name="start_server",
        description="Start a background server/process. Tracked with PID registry.",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Identifier e.g. 'dev-server'"},
                "command": {"type": "string", "description": "Command to run"},
                "cwd": {"type": "string", "description": "Working directory (optional)"},
            },
            "required": ["name", "command"]
        },
        handler=lambda name, command, cwd="": server_ops.tool_start_server(
            name, command, sandbox, store, cwd
        ),
        phase=PHASE_EXECUTE,
    ))

    registry.register(ToolDefinition(
        name="stop_server",
        description="Stop a running background process by name.",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Server name"},
            },
            "required": ["name"]
        },
        handler=lambda name: server_ops.tool_stop_server(name, store),
        phase=PHASE_EXECUTE,
    ))

    registry.register(ToolDefinition(
        name="git_commit",
        description="Stage all changes and commit with a message. Runs secret scan.",
        parameters={
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "Commit message (use conventional commits)"},
            },
            "required": ["message"]
        },
        handler=lambda message: git_ops.tool_git_commit(
            sandbox, message, secrets_scanner
        ),
        phase=PHASE_EXECUTE,
    ))

    log.info(
        f"Tool registry built: {len(registry._tools)} tools "
        f"(read={len(registry.get_tool_names([PHASE_READ]))}, "
        f"write={len(registry.get_tool_names([PHASE_WRITE]))}, "
        f"execute={len(registry.get_tool_names([PHASE_EXECUTE]))})"
    )

    return registry
