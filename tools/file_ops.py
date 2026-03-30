"""
File Operations — Read, write, edit, list, search.

All operations:
- Path-fenced via Sandbox (no access outside PROJECT_ROOT)
- Binary detection (skip files with null bytes)
- Encoding-aware (chardet fallback)
- Atomic writes (temp → rename)
- Secret scanning before returning content
"""

import os
import hashlib
import logging
import fnmatch
from pathlib import Path
from typing import Optional

log = logging.getLogger("pluto.tools.file_ops")

# First 8KB checked for binary content
BINARY_CHECK_SIZE = 8192
MAX_FILE_SIZE = 1_000_000  # 1MB — skip larger files
MAX_SEARCH_RESULTS = 50
MAX_LIST_DEPTH = 5
MAX_LIST_FILES = 200


def is_binary(path: Path) -> bool:
    """Check if a file is binary by looking for null bytes in first 8KB."""
    try:
        with open(path, "rb") as f:
            chunk = f.read(BINARY_CHECK_SIZE)
            return b"\x00" in chunk
    except (OSError, IOError):
        return True


def read_file_safe(path: Path, encoding: str = "utf-8") -> tuple[str, str]:
    """
    Read a file with encoding detection fallback.
    Returns (content, encoding_used).
    """
    # Try UTF-8 first (covers ~95% of code files)
    try:
        content = path.read_text(encoding="utf-8")
        return content, "utf-8"
    except UnicodeDecodeError:
        pass

    # Fallback: detect encoding
    try:
        import chardet
        raw = path.read_bytes()
        detected = chardet.detect(raw)
        enc = detected.get("encoding", "utf-8") or "utf-8"
        content = raw.decode(enc, errors="replace")
        return content, enc
    except Exception:
        # Last resort
        content = path.read_text(encoding="utf-8", errors="replace")
        return content, "utf-8-replace"


def tool_read_file(path: str, sandbox, secrets_scanner=None,
                   line_start: int = 0, line_end: int = 0) -> str:
    """
    Read a file with line numbers.
    
    Args:
        path: File path (relative to project root or absolute)
        sandbox: Sandbox instance for path validation
        secrets_scanner: Optional SecretsScanner for redaction
        line_start: Start line (1-indexed, 0 = from beginning)
        line_end: End line (1-indexed, 0 = to end)
    """
    resolved = sandbox.resolve_path(path)
    valid, err = sandbox.validate_path(str(resolved))
    if not valid:
        return f"❌ {err}"

    # Block reads of sensitive files (prevents secret leaks to LLM)
    if sandbox.is_sensitive_read_file(str(resolved)):
        return f"🔒 Cannot read sensitive file: {resolved.name} (secrets protection)"

    # Smart file resolution: if not found, try stripping prefixes and searching
    if not resolved.exists():
        found = _smart_find_file(path, sandbox)
        if found:
            resolved = found
        else:
            return f"❌ Not found: {path} (searched project root too)"

    if not resolved.is_file():
        return f"❌ Not a file: {resolved}"

    if is_binary(resolved):
        size = resolved.stat().st_size
        return f"📦 Binary file: {resolved.name} ({size:,} bytes)"

    if resolved.stat().st_size > MAX_FILE_SIZE:
        return f"⚠️ File too large ({resolved.stat().st_size:,} bytes). Max: {MAX_FILE_SIZE:,}"

    content, encoding = read_file_safe(resolved)
    lines = content.split("\n")

    # Apply line range
    if line_start > 0:
        start_idx = max(0, line_start - 1)
        end_idx = line_end if line_end > 0 else len(lines)
        lines = lines[start_idx:end_idx]
        offset = start_idx
    else:
        offset = 0

    # Redact secrets before sending to LLM
    if secrets_scanner:
        text = "\n".join(lines)
        text, findings = secrets_scanner.scan_and_redact(text)
        lines = text.split("\n")

    # Format with line numbers
    numbered = "\n".join(
        f"{i + offset + 1:4d} │ {line}"
        for i, line in enumerate(lines)
    )

    rel_path = resolved.relative_to(sandbox._root) if str(resolved).startswith(str(sandbox._root)) else resolved
    return f"📄 {rel_path} ({len(lines)} lines, {encoding})\n```\n{numbered}\n```"


def tool_write_file(path: str, content: str, sandbox,
                    secrets_scanner=None) -> str:
    """
    Write/create a file with atomic write pattern.
    temp → verify → rename.
    """
    resolved = sandbox.resolve_path(path)
    valid, err = sandbox.validate_path(str(resolved))
    if not valid:
        return f"❌ {err}"

    if sandbox.is_sensitive_file(str(resolved)):
        return f"❌ Cannot write to sensitive file: {resolved.name}"

    # Block writing secrets
    if secrets_scanner and secrets_scanner.has_secrets(content):
        return "❌ Content contains potential secrets. Remove them before writing."

    try:
        # Ensure parent directory exists
        resolved.parent.mkdir(parents=True, exist_ok=True)

        # Atomic write: temp file → verify → rename
        temp_path = resolved.with_suffix(resolved.suffix + ".pluto_tmp")
        temp_path.write_text(content, encoding="utf-8")

        # Verify write
        readback = temp_path.read_text(encoding="utf-8")
        if hashlib.sha256(readback.encode()).hexdigest() != hashlib.sha256(content.encode()).hexdigest():
            temp_path.unlink(missing_ok=True)
            return "❌ Write verification failed — hash mismatch"

        # Atomic rename
        os.replace(str(temp_path), str(resolved))

        return f"✅ Written {len(content)} chars → {path} (verified ✓)"

    except Exception as e:
        # Cleanup temp file
        try:
            temp_path.unlink(missing_ok=True)
        except Exception:
            pass
        return f"❌ Write failed: {e}"


def tool_edit_file(path: str, old_str: str, new_str: str,
                   sandbox, secrets_scanner=None) -> str:
    """
    Find and replace a specific string in a file (single occurrence).
    Uses atomic write pattern.
    """
    resolved = sandbox.resolve_path(path)
    valid, err = sandbox.validate_path(str(resolved))
    if not valid:
        return f"❌ {err}"

    if not resolved.exists():
        return f"❌ Not found: {resolved}"

    if sandbox.is_sensitive_file(str(resolved)):
        return f"❌ Cannot edit sensitive file: {resolved.name}"

    try:
        content, _ = read_file_safe(resolved)
        count = content.count(old_str)

        if count == 0:
            return f"❌ String not found in {path}. Make sure old_str matches exactly (including whitespace and indentation)."
        if count > 1:
            return f"❌ Found {count} matches — old_str is not unique. Use a LONGER string that includes more surrounding lines to get exactly 1 match."

        # Block writing secrets
        if secrets_scanner and secrets_scanner.has_secrets(new_str):
            return "❌ Replacement contains potential secrets."

        new_content = content.replace(old_str, new_str, 1)

        # Atomic write
        temp_path = resolved.with_suffix(resolved.suffix + ".pluto_tmp")
        temp_path.write_text(new_content, encoding="utf-8")
        os.replace(str(temp_path), str(resolved))

        return f"✅ Edited {path} — 1 replacement made"

    except Exception as e:
        return f"❌ Edit failed: {e}"


def tool_append_to_file(path: str, content: str, sandbox,
                       secrets_scanner=None) -> str:
    """
    Append content to the end of a file.
    Creates the file if it doesn't exist.
    """
    resolved = sandbox.resolve_path(path)
    valid, err = sandbox.validate_path(str(resolved))
    if not valid:
        return f"❌ {err}"

    if sandbox.is_sensitive_file(str(resolved)):
        return f"❌ Cannot write to sensitive file: {resolved.name}"

    if secrets_scanner and secrets_scanner.has_secrets(content):
        return "❌ Content contains potential secrets."

    try:
        resolved.parent.mkdir(parents=True, exist_ok=True)

        # Read existing content
        existing = ""
        if resolved.exists():
            existing, _ = read_file_safe(resolved)

        # Append
        new_content = existing.rstrip("\n") + "\n" + content + "\n" if existing else content + "\n"

        # Atomic write
        temp_path = resolved.with_suffix(resolved.suffix + ".pluto_tmp")
        temp_path.write_text(new_content, encoding="utf-8")
        os.replace(str(temp_path), str(resolved))

        return f"✅ Appended {len(content)} chars to {path}"

    except Exception as e:
        return f"❌ Append failed: {e}"


def tool_list_files(path: str, sandbox, pattern: str = "") -> str:
    """List files in a directory as a tree."""
    base = sandbox.resolve_path(path) if path else Path(sandbox._root)
    valid, err = sandbox.validate_path(str(base))
    if not valid:
        return f"❌ {err}"

    if not base.exists():
        return f"❌ Not found: {base}"

    # Load .plutoignore patterns
    ignore_patterns = _load_plutoignore(sandbox._root)

    if pattern:
        files = sorted(base.glob(pattern))
        files = [f for f in files if not _should_ignore(f, sandbox._root, ignore_patterns)]
        return "\n".join(
            str(f.relative_to(base)) for f in files[:MAX_LIST_FILES]
        ) or f"No files matching '{pattern}'"

    lines = [f"📁 {base}"]
    file_count = [0]

    def walk(p, prefix="", depth=0):
        if depth > MAX_LIST_DEPTH or file_count[0] > MAX_LIST_FILES:
            return
        try:
            items = sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
        except PermissionError:
            return

        visible = [
            item for item in items
            if not _should_ignore(item, sandbox._root, ignore_patterns)
        ]

        for i, item in enumerate(visible):
            if file_count[0] > MAX_LIST_FILES:
                lines.append(f"{prefix}  ... ({len(visible) - i} more)")
                break

            is_last = i == len(visible) - 1
            connector = "└── " if is_last else "├── "
            suffix = "/" if item.is_dir() else ""
            lines.append(f"{prefix}{connector}{item.name}{suffix}")
            file_count[0] += 1

            if item.is_dir():
                extension = "    " if is_last else "│   "
                walk(item, prefix + extension, depth + 1)

    walk(base)
    return "\n".join(lines)


def tool_search_in_files(query: str, sandbox, path: str = "",
                         file_pattern: str = "") -> str:
    """Search for a string across files in the project."""
    base = sandbox.resolve_path(path) if path else Path(sandbox._root)
    valid, err = sandbox.validate_path(str(base))
    if not valid:
        return f"❌ {err}"

    ignore_patterns = _load_plutoignore(sandbox._root)
    results = []

    glob_pattern = file_pattern or "**/*"

    for filepath in base.glob(glob_pattern):
        if len(results) >= MAX_SEARCH_RESULTS:
            break

        if not filepath.is_file():
            continue
        if _should_ignore(filepath, sandbox._root, ignore_patterns):
            continue
        if is_binary(filepath):
            continue
        if filepath.stat().st_size > MAX_FILE_SIZE:
            continue

        try:
            content, _ = read_file_safe(filepath)
            for i, line in enumerate(content.split("\n"), 1):
                if query.lower() in line.lower():
                    rel = filepath.relative_to(sandbox._root)
                    results.append(f"{rel}:{i}: {line.strip()[:120]}")
                    if len(results) >= MAX_SEARCH_RESULTS:
                        break
        except Exception:
            continue

    if not results:
        return f"No matches for '{query}'"

    header = f"🔍 Found {len(results)} match(es) for '{query}':\n"
    return header + "\n".join(results)


# Module-level cache for .plutoignore (keyed by mtime to auto-invalidate)
_plutoignore_cache: dict[str, tuple[float, list[str]]] = {}


def _load_plutoignore(project_root: Path) -> list[str]:
    """Load .plutoignore patterns (cached, invalidated on file change)."""
    ignore_file = project_root / ".plutoignore"
    if not ignore_file.exists():
        return []

    cache_key = str(ignore_file)
    try:
        current_mtime = ignore_file.stat().st_mtime
    except OSError:
        return []

    # Return cached result if file hasn't changed
    if cache_key in _plutoignore_cache:
        cached_mtime, cached_patterns = _plutoignore_cache[cache_key]
        if cached_mtime == current_mtime:
            return cached_patterns

    patterns = []
    for line in ignore_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            patterns.append(line)

    _plutoignore_cache[cache_key] = (current_mtime, patterns)
    return patterns


def _should_ignore(path: Path, project_root: Path, patterns: list[str]) -> bool:
    """Check if a path matches any .plutoignore pattern."""
    try:
        rel = str(path.relative_to(project_root)).replace("\\", "/")
    except ValueError:
        return False

    name = path.name

    # Always ignore these (hardcoded)
    if name in (".git", "__pycache__", "node_modules", ".pluto"):
        return True
    if name.startswith(".") and name not in (".plutoignore", ".gitignore", ".env.example"):
        return False  # Don't auto-ignore all dotfiles

    for pattern in patterns:
        pattern = pattern.rstrip("/")
        # Match against filename
        if fnmatch.fnmatch(name, pattern):
            return True
        # Match against relative path
        if fnmatch.fnmatch(rel, pattern):
            return True
        # Match with ** prefix
        if fnmatch.fnmatch(rel, f"**/{pattern}"):
            return True

    return False


def _smart_find_file(path: str, sandbox) -> Optional[Path]:
    """
    Try to find a file when the given path doesn't exist.
    Local models often prepend wrong prefixes like src/, lib/, etc.
    """
    filename = Path(path).name
    root = Path(sandbox._root)

    # Try just the filename in project root
    candidate = root / filename
    if candidate.exists() and candidate.is_file():
        return candidate

    # Strip common wrong prefixes
    clean_path = path
    for prefix in ("src/", "lib/", "app/", "source/", "./"):
        if clean_path.startswith(prefix):
            clean_path = clean_path[len(prefix):]
            break

    if clean_path != path:
        candidate = root / clean_path
        if candidate.exists() and candidate.is_file():
            return candidate

    # Search project for the filename (max depth 3)
    try:
        for match in root.rglob(filename):
            if match.is_file():
                valid, _ = sandbox.validate_path(str(match))
                if valid:
                    return match
    except Exception:
        pass

    return None
