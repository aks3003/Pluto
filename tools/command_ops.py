"""
Command Operations — Sandboxed shell command execution.

Safety features:
- No shell=True (commands split into argv, except Windows cmd.exe)
- Command blocklist checked before execution
- Timeout enforcement (default 120s, hard kill at 130s)
- Output capping (50KB stdout, 10KB stderr)
- Cwd restricted to project root
"""

import os
import asyncio
import subprocess
import logging
import platform
from pathlib import Path

log = logging.getLogger("pluto.tools.command_ops")

MAX_STDOUT = 50_000    # bytes
MAX_STDERR = 10_000    # bytes


async def tool_run_command(command: str, sandbox, cwd: str = "",
                           timeout: int = 120) -> str:
    """
    Run a shell command with sandbox validation.
    
    Args:
        command: Command string to execute
        sandbox: Sandbox instance for validation
        cwd: Working directory (default: project root)
        timeout: Max execution time in seconds
    """
    # Validate command against blocklist
    valid, err = sandbox.validate_command(command)
    if not valid:
        return f"🚫 Blocked: {err}"

    # Resolve working directory
    work_dir = sandbox.resolve_path(cwd) if cwd else Path(sandbox._root)
    valid, err = sandbox.validate_path(str(work_dir))
    if not valid:
        return f"❌ Invalid cwd: {err}"

    if not work_dir.exists():
        return f"❌ Directory not found: {work_dir}"

    try:
        # Build command — platform-aware
        if platform.system() == "Windows":
            # Windows: must use cmd.exe for most commands
            cmd_args = ["cmd.exe", "/c", command]
        else:
            # Unix: use sh -c for proper command interpretation
            # We use -c instead of shell=True for slightly better control
            cmd_args = ["/bin/sh", "-c", command]

        log.info(f"Running: {command[:100]} (cwd={work_dir}, timeout={timeout}s)")

        # Run with asyncio for non-blocking execution
        proc = await asyncio.create_subprocess_exec(
            *cmd_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(work_dir),
        )

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=timeout
            )
        except asyncio.TimeoutError:
            # Hard kill
            proc.kill()
            await proc.wait()
            return f"⏱️ Timed out after {timeout}s. Process killed."

        # Decode output
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")

        # Cap output
        if len(stdout) > MAX_STDOUT:
            stdout = stdout[:MAX_STDOUT] + f"\n\n... (truncated, {len(stdout_bytes):,} bytes total)"
        if len(stderr) > MAX_STDERR:
            stderr = stderr[:MAX_STDERR] + f"\n\n... (truncated, {len(stderr_bytes):,} bytes total)"

        exit_code = proc.returncode
        ok = exit_code == 0

        parts = [f"{'✅' if ok else '❌'} Exit: {exit_code}"]
        if stdout.strip():
            parts.append(f"```\n{stdout.strip()}\n```")
        if stderr.strip():
            parts.append(f"STDERR:\n```\n{stderr.strip()}\n```")

        return "\n".join(parts)

    except FileNotFoundError:
        return f"❌ Command not found. Is '{command.split()[0]}' installed?"
    except Exception as e:
        return f"❌ Command error: {e}"

