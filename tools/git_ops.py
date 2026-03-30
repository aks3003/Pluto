"""
Git Operations — Version control with safety features.

Features:
- Auto-checkpoint before destructive actions
- Conventional commit messages
- Secret scanning before commits
- Rollback to checkpoints
- Diff preview generation
"""

import difflib
import asyncio
import logging
import platform
from pathlib import Path

log = logging.getLogger("pluto.tools.git_ops")


async def _git(args: str, cwd: str) -> tuple[int, str, str]:
    """Run a git command and return (exit_code, stdout, stderr)."""
    if platform.system() == "Windows":
        cmd = ["cmd.exe", "/c", f"git {args}"]
    else:
        cmd = ["/bin/sh", "-c", f"git {args}"]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
    )
    stdout, stderr = await proc.communicate()
    return (
        proc.returncode,
        stdout.decode("utf-8", errors="replace").strip(),
        stderr.decode("utf-8", errors="replace").strip(),
    )


async def tool_git_status(sandbox) -> str:
    """Get git status of the project."""
    cwd = str(sandbox._root)
    code, out, err = await _git("status --short", cwd)

    if code != 0:
        if "not a git repository" in err:
            return "ℹ️ Not a git repository. Run `git init` to initialize."
        return f"❌ git status failed: {err}"

    if not out:
        return "✅ Working tree clean — no changes"

    # Count changes
    lines = out.strip().split("\n")
    modified = sum(1 for l in lines if l.startswith(" M") or l.startswith("M "))
    added = sum(1 for l in lines if l.startswith("??") or l.startswith("A "))
    deleted = sum(1 for l in lines if l.startswith(" D") or l.startswith("D "))

    header = f"📊 {len(lines)} change(s): {modified} modified, {added} added, {deleted} deleted\n"
    return header + "```\n" + out + "\n```"


async def tool_git_diff(sandbox, path: str = "") -> str:
    """Show git diff (optionally for a specific file)."""
    cwd = str(sandbox._root)
    args = f"diff {'-- ' + path if path else ''}"
    code, out, err = await _git(args, cwd)

    if code != 0:
        return f"❌ git diff failed: {err}"

    if not out:
        return "No changes to show."

    # Truncate long diffs
    if len(out) > 4000:
        out = out[:3900] + "\n\n... (diff truncated)"

    return f"```diff\n{out}\n```"


async def tool_git_checkpoint(sandbox, tag_name: str) -> str:
    """
    Create a checkpoint (stash current state + tag).
    Used before destructive operations for rollback.
    """
    cwd = str(sandbox._root)

    # Stage all changes
    code, _, err = await _git("add -A", cwd)
    if code != 0:
        return f"❌ git add failed: {err}"

    # Create commit
    code, _, err = await _git(
        f'commit --allow-empty -m "checkpoint: {tag_name}"', cwd
    )
    if code != 0 and "nothing to commit" not in err:
        return f"❌ git commit failed: {err}"

    # Create tag
    code, _, err = await _git(f"tag -f {tag_name}", cwd)
    if code != 0:
        return f"❌ git tag failed: {err}"

    return f"📌 Checkpoint created: `{tag_name}`"


async def tool_git_rollback(sandbox, tag_name: str) -> str:
    """Rollback to a checkpoint tag."""
    cwd = str(sandbox._root)

    # Verify tag exists
    code, _, _ = await _git(f"rev-parse {tag_name}", cwd)
    if code != 0:
        return f"❌ Checkpoint '{tag_name}' not found"

    # Hard reset to tag
    code, _, err = await _git(f"reset --hard {tag_name}", cwd)
    if code != 0:
        return f"❌ Rollback failed: {err}"

    # Clean up tag
    await _git(f"tag -d {tag_name}", cwd)

    return f"↩️ Rolled back to checkpoint `{tag_name}`"


async def tool_git_commit(sandbox, message: str,
                          secrets_scanner=None) -> str:
    """
    Commit staged changes with conventional commit message.
    Runs secret scan before committing.
    """
    cwd = str(sandbox._root)

    # Pre-commit secret scan
    if secrets_scanner:
        code, diff_out, _ = await _git("diff --cached", cwd)
        if code == 0 and diff_out:
            has_secrets = secrets_scanner.has_secrets(diff_out)
            if has_secrets:
                return (
                    "🚫 Commit blocked — potential secrets detected in staged changes!\n"
                    "Review your changes and remove any API keys, tokens, or passwords."
                )

    # Stage all
    code, _, err = await _git("add -A", cwd)
    if code != 0:
        return f"❌ git add failed: {err}"

    # Commit
    code, out, err = await _git(f'commit -m "{message}"', cwd)
    if code != 0:
        if "nothing to commit" in (out + err):
            return "ℹ️ Nothing to commit — working tree clean"
        return f"❌ git commit failed: {err}"

    return f"✅ Committed: `{message}`\n{out}"


def generate_diff_preview(file_path: str, old_content: str,
                          new_content: str) -> str:
    """
    Generate a unified diff preview (Myers algorithm via difflib).
    Used in Telegram approval flow.
    """
    diff_lines = list(difflib.unified_diff(
        old_content.splitlines(keepends=True),
        new_content.splitlines(keepends=True),
        fromfile=f"a/{file_path}",
        tofile=f"b/{file_path}",
        n=3,  # 3 lines of context
    ))

    if not diff_lines:
        return "No changes."

    return "".join(diff_lines)
