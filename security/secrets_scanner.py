"""
Secrets Scanner — Detect and redact credentials in file content.

Scans content before sending to LLM context.
Detects: API keys, JWT secrets, AWS keys, GitHub tokens, etc.
"""

import re
import logging
from typing import NamedTuple

log = logging.getLogger("pluto.security.secrets")


class SecretFinding(NamedTuple):
    pattern_name: str
    matched_text: str  # First/last 4 chars only (for logging)
    position: int


# Regex patterns for common secrets
SECRET_PATTERNS = [
    # Generic secrets in assignments
    ("api_key_assignment",
     r'(?i)(api[_-]?key|secret[_-]?key|access[_-]?key|auth[_-]?token|private[_-]?key)\s*[=:]\s*["\']([a-zA-Z0-9\-_\.]{20,})["\']'),
    ("password_assignment",
     r'(?i)(password|passwd|pwd)\s*[=:]\s*["\']([^\s"\']{8,})["\']'),

    # Provider-specific
    ("aws_access_key",
     r'(?:AKIA|ABIA|ACCA|ASIA)[A-Z0-9]{16}'),
    ("openai_key",
     r'sk-[a-zA-Z0-9]{40,}'),
    ("github_token",
     r'gh[ps]_[a-zA-Z0-9]{36,}'),
    ("github_fine_grained",
     r'github_pat_[a-zA-Z0-9_]{22,}'),

    # Bearer tokens
    ("bearer_token",
     r'(?i)bearer\s+[a-zA-Z0-9\-_\.]{20,}'),

    # Connection strings
    ("connection_string",
     r'(?i)(mongodb|postgres|mysql|redis)://[^\s"\']+:[^\s"\']+@[^\s"\']+'),

    # JWT tokens (three base64 segments separated by dots)
    ("jwt_token",
     r'eyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}\.[a-zA-Z0-9_-]{10,}'),
]

COMPILED_PATTERNS = [(name, re.compile(pattern)) for name, pattern in SECRET_PATTERNS]


class SecretsScanner:
    """
    Scan and redact secrets in text content.
    
    Usage:
        scanner = SecretsScanner()
        clean, findings = scanner.scan_and_redact(file_content)
        # clean = content with secrets replaced by [REDACTED]
        # findings = list of SecretFinding for logging
    """

    def __init__(self, extra_patterns: list[tuple[str, str]] | None = None):
        self._patterns = list(COMPILED_PATTERNS)
        if extra_patterns:
            for name, pattern in extra_patterns:
                self._patterns.append((name, re.compile(pattern)))

    def scan_and_redact(self, content: str) -> tuple[str, list[SecretFinding]]:
        """
        Scan content for secrets and replace with [REDACTED].
        Returns (redacted_content, list_of_findings).
        """
        findings = []

        for name, pattern in self._patterns:
            for match in pattern.finditer(content):
                matched = match.group()
                # Only log first/last 4 chars for safety
                safe_preview = matched[:4] + "..." + matched[-4:] if len(matched) > 8 else "***"

                findings.append(SecretFinding(
                    pattern_name=name,
                    matched_text=safe_preview,
                    position=match.start()
                ))

                content = content.replace(matched, f"[REDACTED:{name}]")

        if findings:
            log.warning(f"Redacted {len(findings)} potential secret(s): "
                       f"{', '.join(f.pattern_name for f in findings)}")

        return content, findings

    def has_secrets(self, content: str) -> bool:
        """Quick check: does content contain any secrets?"""
        for _, pattern in self._patterns:
            if pattern.search(content):
                return True
        return False

    def redact_for_display(self, text: str) -> str:
        """Redact secrets for safe display (e.g., in Telegram messages)."""
        result, _ = self.scan_and_redact(text)
        return result
