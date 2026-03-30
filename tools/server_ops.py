"""
Server Operations — Start, stop, monitor background processes.

Features:
- PID registry in SQLite (survives crashes)
- Orphaned process cleanup on startup
- Log file rotation
- Status monitoring
"""

import os
import asyncio
import signal
import logging
import platform
from pathlib import Path
from datetime import datetime

log = logging.getLogger("pluto.tools.server_ops")

# In-memory process tracking (supplemented by DB registry)
_running_processes: dict[str, dict] = {}


async def tool_start_server(name: str, command: str, sandbox, store,
                            cwd: str = "") -> str:
    """Start a background server/process with tracking."""
    # Check if already running
    if name in _running_processes:
        info = _running_processes[name]
        proc = info.get("proc")
        if proc and proc.returncode is None:
            return f"⚠️ '{name}' already running (PID {proc.pid})"

    valid, err = sandbox.validate_command(command)
    if not valid:
        return f"🚫 Blocked: {err}"

    work_dir = sandbox.resolve_path(cwd) if cwd else Path(sandbox._root)
    log_file_path = Path(sandbox._root) / ".pluto" / f"{name}.log"
    log_file_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        # Build command
        if platform.system() == "Windows":
            cmd_args = ["cmd.exe", "/c", command]
        else:
            cmd_args = ["/bin/sh", "-c", command]

        # Open log file
        log_file = open(log_file_path, "w")

        # Start process
        proc = await asyncio.create_subprocess_exec(
            *cmd_args,
            stdout=log_file,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(work_dir),
        )

        # Track in memory
        _running_processes[name] = {
            "proc": proc,
            "command": command,
            "started_at": datetime.now().isoformat(),
            "log_file": str(log_file_path),
            "cwd": str(work_dir),
        }

        # Track in DB (for crash recovery)
        await store.register_server(name, proc.pid, command,
                                    str(work_dir), str(log_file_path))

        # Wait a moment to see if it crashes immediately
        await asyncio.sleep(1.5)

        if proc.returncode is not None:
            await store.unregister_server(name)
            del _running_processes[name]
            # Read crash log
            try:
                crash_log = Path(log_file_path).read_text()[-500:]
            except Exception as e:
                crash_log = f"(could not read log: {e})"
            return f"❌ '{name}' crashed immediately (exit {proc.returncode}):\n```\n{crash_log}\n```"

        return (
            f"🚀 Started *{name}* (PID {proc.pid})\n"
            f"`{command}`\n"
            f"Logs → `.pluto/{name}.log`"
        )

    except Exception as e:
        return f"❌ Failed to start: {e}"


async def tool_stop_server(name: str, store) -> str:
    """Stop a running background process."""
    if name not in _running_processes:
        return f"❌ No process named '{name}'"

    info = _running_processes[name]
    proc = info.get("proc")

    if proc is None or proc.returncode is not None:
        del _running_processes[name]
        await store.unregister_server(name)
        return f"ℹ️ '{name}' was already stopped"

    # Graceful termination
    try:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
    except ProcessLookupError:
        pass

    # Calculate uptime
    uptime_str = ""
    try:
        started = datetime.fromisoformat(info["started_at"])
        secs = int((datetime.now() - started).total_seconds())
        uptime_str = f" (uptime: {secs // 3600}h {(secs % 3600) // 60}m {secs % 60}s)"
    except Exception as e:
        log.debug(f"Could not parse uptime for '{name}': {e}")

    del _running_processes[name]
    await store.unregister_server(name)

    return f"🛑 Stopped *{name}*{uptime_str}"


async def tool_server_logs(name: str, lines: int = 30) -> str:
    """Get last N lines from a server's log file."""
    if name not in _running_processes:
        return f"❌ No server named '{name}'"

    info = _running_processes[name]
    log_path = info.get("log_file", "")

    if not log_path or not Path(log_path).exists():
        return f"❌ Log file not found for '{name}'"

    try:
        content = Path(log_path).read_text(encoding="utf-8", errors="replace")
        log_lines = content.split("\n")
        tail = "\n".join(log_lines[-lines:])

        proc = info.get("proc")
        if proc and proc.returncode is None:
            status = "✅ running"
        elif proc:
            status = f"💀 crashed (exit {proc.returncode})"
        else:
            status = "❓ unknown"

        return f"📋 *{name}* [{status}]\n```\n{tail or '(empty log)'}\n```"

    except Exception as e:
        return f"❌ Error reading logs: {e}"


async def tool_list_servers() -> str:
    """List all tracked background processes."""
    if not _running_processes:
        return "No tracked processes."

    lines = ["*Tracked Processes:*"]
    for name, info in _running_processes.items():
        proc = info.get("proc")
        if proc and proc.returncode is None:
            status = f"✅ running (PID {proc.pid})"
        elif proc:
            status = f"💀 stopped (exit {proc.returncode})"
        else:
            status = "❓ unknown"

        uptime = ""
        try:
            started = datetime.fromisoformat(info["started_at"])
            secs = int((datetime.now() - started).total_seconds())
            uptime = f" | up {secs // 3600}h{(secs % 3600) // 60}m"
        except Exception as e:
            log.debug(f"Could not parse uptime for '{name}': {e}")

        lines.append(f"• *{name}* — {status}{uptime}\n  `{info.get('command', '')}`")

    return "\n".join(lines)


async def cleanup_orphaned_servers(store) -> int:
    """
    Kill processes registered in DB but not running (from crashes).
    Called on startup. Returns number cleaned up.
    """
    servers = await store.get_all_servers()
    cleaned = 0

    for name, pid, command, cwd, started_at, log_file in servers:
        try:
            # Check if process is still running
            if platform.system() == "Windows":
                # On Windows, try to open the process
                import ctypes
                kernel32 = ctypes.windll.kernel32
                handle = kernel32.OpenProcess(0x0400, False, pid)  # PROCESS_QUERY_INFORMATION
                if handle:
                    kernel32.CloseHandle(handle)
                    # Process exists — kill it
                    os.kill(pid, signal.SIGTERM)
                    log.info(f"Killed orphaned server '{name}' (PID {pid})")
                    cleaned += 1
            else:
                # Unix: signal 0 checks existence
                os.kill(pid, 0)
                os.kill(pid, signal.SIGTERM)
                log.info(f"Killed orphaned server '{name}' (PID {pid})")
                cleaned += 1
        except (ProcessLookupError, PermissionError, OSError):
            pass  # Process already dead

        # Clean up DB entry regardless
        await store.unregister_server(name)

    if cleaned:
        log.info(f"Cleaned up {cleaned} orphaned server(s)")

    return cleaned
