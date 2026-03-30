"""
Command Sandbox — Path fencing + command blocklist.

Prevents:
- File access outside PROJECT_ROOT (symlink traversal blocked)
- Dangerous commands (rm -rf /, format C:, etc.)
- Shell injection (no shell=True, commands split into argv)
- Runaway processes (timeout + output caps)
"""

import re
import os
import shlex
import logging
import platform
from pathlib import Path
from typing import Optional

log = logging.getLogger("pluto.security.sandbox")

# Commands that should NEVER be executed
BLOCKED_PATTERNS = [
    # Unix destructive
    r"rm\s+-rf\s+/",
    r"rm\s+-rf\s+~",
    r"rm\s+-rf\s+\*",
    r"mkfs\.",
    r"dd\s+.*of=/dev/",
    r">\s*/dev/sd",
    # Fork bomb
    r":\(\)\{",
    r":\s*\(\s*\)\s*\{",
    # Windows destructive
    r"format\s+[a-zA-Z]:",
    r"del\s+/[sS]",
    r"rd\s+/[sS]",
    r"rmdir\s+/[sS]",
    # Download and execute
    r"curl.*\|\s*(ba)?sh",
    r"wget.*\|\s*(ba)?sh",
    r"powershell\s+-e(nc(odedcommand)?)?",
    # System commands
    r"\bshutdown\b",
    r"\breboot\b",
    r"\binit\s+0\b",
    # Privilege escalation
    r"\bchmod\s+777\s+/",
    r"\bchown\s+.*\s+/",
]

BLOCKED_REGEX = [re.compile(p, re.IGNORECASE) for p in BLOCKED_PATTERNS]

# File patterns to never write
SENSITIVE_WRITE_FILES = {
    ".env", ".env.local", ".env.production",
    "id_rsa", "id_ed25519", ".ssh/config",
    "credentials.json", "service-account.json",
}

# File patterns to never read (prevents secret leaks to LLM context)
SENSITIVE_READ_FILES = {
    ".env", ".env.local", ".env.production",
    ".env.staging", ".env.development",
    "id_rsa", "id_ed25519",
    "credentials.json", "service-account.json",
}


class Sandbox:
    """
    Security sandbox for file and command operations.
    
    Usage:
        sandbox = Sandbox(project_root="/path/to/project")
        sandbox.validate_path("/path/to/project/src/app.py")  # OK
        sandbox.validate_path("/etc/passwd")                   # BLOCKED
        sandbox.validate_command("npm test")                   # OK
        sandbox.validate_command("rm -rf /")                   # BLOCKED
    """

    def __init__(self, project_root: str):
        self._root = Path(project_root).resolve()
        self._is_windows = platform.system() == "Windows"
        log.info(f"Sandbox initialized: root={self._root}")

    def validate_path(self, path: str) -> tuple[bool, str]:
        """
        Validate a file path is within project root.
        Returns (is_valid, error_message).
        Follows symlinks and resolves to catch traversal attacks.
        """
        try:
            resolved = Path(path).resolve()

            # If relative, resolve against project root
            if not Path(path).is_absolute():
                resolved = (self._root / path).resolve()

            # Check it's within project root
            try:
                resolved.relative_to(self._root)
            except ValueError:
                return False, f"Path escapes project root: {resolved} is not under {self._root}"

            return True, ""

        except Exception as e:
            return False, f"Invalid path: {e}"

    def validate_command(self, command: str) -> tuple[bool, str]:
        """
        Validate a command against the blocklist.
        Returns (is_valid, error_message).
        """
        for pattern in BLOCKED_REGEX:
            if pattern.search(command):
                return False, f"Blocked command pattern: {pattern.pattern}"

        return True, ""

    def split_command(self, command: str) -> list[str]:
        """
        Split a command string into argv list (no shell=True).
        Platform-aware: uses shlex on Unix, manual split on Windows.
        """
        if self._is_windows:
            # Windows cmd doesn't use shlex-style quoting
            # Simple split, preserving quoted strings
            return self._windows_split(command)
        else:
            return shlex.split(command)

    def _windows_split(self, command: str) -> list[str]:
        """Basic Windows command splitting."""
        # For Windows, we actually need cmd.exe for most commands
        # Return as cmd /c <command> so subprocess can handle it
        return ["cmd.exe", "/c", command]

    def is_sensitive_file(self, path: str) -> bool:
        """Check if a file is sensitive for writes."""
        filename = Path(path).name
        return filename in SENSITIVE_WRITE_FILES

    def is_sensitive_read_file(self, path: str) -> bool:
        """Check if a file is sensitive for reads (blocks LLM access)."""
        filename = Path(path).name
        return filename in SENSITIVE_READ_FILES

    def resolve_path(self, path: str) -> Path:
        """Resolve a path against project root (for relative paths)."""
        p = Path(path)
        if p.is_absolute():
            return p.resolve()
        return (self._root / p).resolve()
