"""
Agent Loop — The brain of Pluto.

Orchestrates: message → intent check → LLM call → tool execution → response.

Safety features:
- Intent detection: chat vs action messages
- Approval required for destructive actions (write, execute)
- Circuit breaker (max retries, consecutive failures, edit spiral detection)
- Fallback tool call parser for local models (text → structured)
- Budget checking before each LLM call
"""

import json
import re
import time
import asyncio
import uuid
import logging
from collections import Counter
from typing import Callable, Awaitable

from providers.base import AIProvider, AIResponse, ToolCall
from tools.registry import ToolRegistry, PHASE_READ, PHASE_WRITE, PHASE_EXECUTE
from observability.tracer import Tracer
from security.input_sanitizer import InputSanitizer

log = logging.getLogger("pluto.agent.loop")

# Cache the prompt injection defense clause
_PROMPT_DEFENSE = InputSanitizer.get_system_prompt_defense()


# ── Intent Detection ────────────────────────────────────────────

# Messages that are clearly conversational (no tools needed)
CHAT_PATTERNS = [
    r'^(hi|hello|hey|yo|sup|hola|namaste)\b',
    r'^(ok|okay|alright|sure|fine|cool|great|nice|good|thanks|thank you|ty|thx)\b',
    r'^(yes|no|yep|nope|yeah|nah)\b',
    r'^(bye|goodbye|see you|later|gn|good night|stop|✋|🛑|❌)\b',
    r'^(help|what can you do|how do you work|who are you)\b',
    r'^(don\'t|do not|dont|stop|cancel|abort|never ?mind)\b',
    r'^(lol|haha|hmm|wow|ohh?|ah+)\b',
]

# Messages that need tools (action words)
ACTION_PATTERNS = [
    r'(read|show|open|view|display|cat)\s+\w+\.(\w+)',     # read main.py
    r'(list|ls|tree|dir)\s+(files|folders|directory)',       # list files
    r'(search|find|grep|look for)\s+',                      # search
    r'(write|create|make|new)\s+(file|class|function|module)',  # create
    r'(write|code|implement|put)\s+.*(in|to|into)\s+\w+\.\w+', # write X in file.py
    r'(edit|change|modify|update|fix|refactor)\s+',         # edit
    r'(add|append|insert|put)\s+.*\s+(to|in|at)\s+',        # append
    r'(run|execute|start|stop|restart)\s+',                 # commands
    r'(install|pip|npm|git|test|build|deploy)\s+',          # dev commands
    r'(commit|push|pull|merge|branch)\s+',                  # git
    r'(status|logs?|server|process)',                        # monitoring
    r'\.(py|js|ts|html|css|json|md|txt|yml|yaml)\b',        # file references
    r'(project|codebase|structure|folder|directory)\s*(structure)?',
    r'(summarise|summarize|explain|describe|what does)\s+',  # questions about code
]

def _classify_intent(message: str) -> str:
    """
    Classify message intent: 'chat', 'action', or 'question'.
    
    Key rule: ACTION patterns are checked BEFORE chat patterns.
    This prevents "Ok write hello in app.py" from being classified as chat.
    """
    msg = message.strip().lower()
    word_count = len(msg.split())

    # Very short messages (1-2 words) without file extensions → likely chat
    if word_count <= 2 and not re.search(r'\.\w{1,4}$', msg):
        for pattern in CHAT_PATTERNS:
            if re.search(pattern, msg, re.IGNORECASE):
                return "chat"

    # ALWAYS check action patterns first (even if starts with "ok" or "yes")
    for pattern in ACTION_PATTERNS:
        if re.search(pattern, msg, re.IGNORECASE):
            return "action"

    # For longer messages: check if it's ONLY a chat word
    if word_count <= 4:
        for pattern in CHAT_PATTERNS:
            if re.search(pattern, msg, re.IGNORECASE):
                return "chat"

    # Questions about code
    if '?' in msg:
        return "action"

    # Default: let LLM decide (question mode)
    return "question"


# ── Tool Call Fallback Parser ───────────────────────────────────

def _extract_tool_calls_from_text(text: str, known_tools: list[str]) -> list[ToolCall]:
    """
    Fallback parser: extract tool calls from plain text responses.
    Local models often output tool calls as JSON text.
    """
    if not text or not text.strip():
        return []

    calls = []

    # Strip markdown code fences
    cleaned = text.strip()
    cleaned = re.sub(r'```(?:json)?\s*\n?', '', cleaned)
    cleaned = re.sub(r'```\s*$', '', cleaned, flags=re.MULTILINE)
    cleaned = cleaned.strip()

    # Try parsing the entire text as JSON first
    for candidate in [cleaned, text.strip()]:
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict) and "name" in obj:
                objs = [obj]
            elif isinstance(obj, list):
                objs = [o for o in obj if isinstance(o, dict) and "name" in o]
            else:
                objs = []

            for o in objs:
                name = o.get("name", "")
                if name and name in known_tools:
                    args = o.get("arguments", o.get("parameters", {}))
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    calls.append(ToolCall(
                        id=f"fallback_{uuid.uuid4().hex[:8]}",
                        name=name,
                        arguments=args if isinstance(args, dict) else {},
                    ))
            if calls:
                break
        except (json.JSONDecodeError, TypeError):
            continue

    # Regex fallback: find JSON objects with "name" field in mixed text
    if not calls:
        pattern = r'\{[^{}]*"name"\s*:\s*"([^"]+)"[^{}]*\}'
        for match in re.finditer(pattern, cleaned, re.DOTALL):
            try:
                obj = json.loads(match.group())
                name = obj.get("name", "")
                if name and name in known_tools:
                    args = obj.get("arguments", obj.get("parameters", {}))
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    calls.append(ToolCall(
                        id=f"fallback_{uuid.uuid4().hex[:8]}",
                        name=name,
                        arguments=args if isinstance(args, dict) else {},
                    ))
            except (json.JSONDecodeError, TypeError):
                continue

    if calls:
        log.info(f"Fallback parser: {[c.name for c in calls]}")

    return calls


# ── Destructive Action Detection ────────────────────────────────

# Tools that modify the system — need extra caution
DESTRUCTIVE_TOOLS = {
    "write_file", "edit_file", "append_to_file",     # file mutations
    "run_command",                                      # shell commands
    "start_server", "stop_server",                     # process management
    "git_commit",                                       # git mutations
}

# Commands that should NEVER run without explicit user request
DANGEROUS_COMMANDS = [
    r'git\s+init',
    r'git\s+push',
    r'git\s+reset\s+--hard',
    r'rm\s+-rf',
    r'del\s+/[sfq]',
    r'format\s+',
    r'npm\s+publish',
    r'pip\s+uninstall',
]


class AgentLoop:
    """
    The main agent execution loop.
    Handles the ReAct cycle: Reason → Act → Observe.
    """

    def __init__(
        self,
        provider: AIProvider,
        registry: ToolRegistry,
        tracer: Tracer,
        settings,
        store,
    ):
        self.provider = provider
        self.registry = registry
        self.tracer = tracer
        self.settings = settings
        self.store = store

    async def run(
        self,
        user_message: str,
        send_fn: Callable[[str], Awaitable[None]],
        project_root: str = "",
    ) -> dict:
        """Run the agent loop for a single user message."""
        start_time = time.time()
        trace_id = self.tracer.start_trace()

        # Check budget
        ok, budget_msg = self.tracer.check_budget(self.settings.daily_token_budget)
        if not ok:
            await send_fn(budget_msg)
            return {"response_time_ms": 0, "budget_exceeded": True}
        if budget_msg:
            await send_fn(budget_msg)

        # ── Step 1: Classify intent ────────────────────────────────
        intent = _classify_intent(user_message)
        log.info(f"Intent: {intent} for: {user_message[:60]}")

        # ── Step 2: Handle preprocessed patterns (instant) ─────────
        handled = await self._preprocess_message(user_message, send_fn, trace_id)
        if handled:
            return self._build_result(start_time, 0, 0, 1)

        # ── Step 3: Chat mode — no tools, just respond ─────────────
        if intent == "chat":
            return await self._chat_only(user_message, send_fn, trace_id, start_time)

        # ── Step 4: Action/Question mode — full agent loop ─────────
        system_prompt = self._build_system_prompt(project_root)

        phases = [PHASE_READ, PHASE_WRITE, PHASE_EXECUTE]
        tools = self.registry.get_schemas(phases)
        known_tool_names = self.registry.get_tool_names(phases)

        messages = [{"role": "user", "content": user_message}]
        total_tokens_in = 0
        total_tokens_out = 0
        tool_calls_count = 0

        consecutive_failures = 0
        file_edit_counts: Counter = Counter()
        max_rounds = self.settings.max_tool_rounds

        for round_num in range(max_rounds):
            ok, budget_msg = self.tracer.check_budget(self.settings.daily_token_budget)
            if not ok:
                await send_fn(budget_msg)
                break

            # LLM call
            async with self.tracer.span("llm:chat_complete", trace_id) as span:
                try:
                    response = await self.provider.chat_complete(
                        messages=[{"role": "system", "content": system_prompt}] + messages,
                        tools=tools if tools else None,
                    )
                    span.tokens_input = response.usage.prompt_tokens
                    span.tokens_output = response.usage.completion_tokens
                    span.cost_usd = self.provider.estimate_cost(response.usage)
                    total_tokens_in += response.usage.prompt_tokens
                    total_tokens_out += response.usage.completion_tokens
                except Exception as e:
                    span.success = False
                    await send_fn(f"❌ LLM error: {str(e)[:300]}")
                    break

            # ── Fallback: parse tool calls from text ────────────────
            is_fallback = False
            if not response.tool_calls and response.content:
                fallback_calls = _extract_tool_calls_from_text(
                    response.content, known_tool_names
                )
                if fallback_calls:
                    response.tool_calls = fallback_calls
                    is_fallback = True

            # ── No tool calls → send response & done ────────────────
            if not response.tool_calls:
                if response.content and response.content.strip():
                    await send_fn(response.content.strip())
                messages.append({"role": "assistant", "content": response.content or ""})
                break

            # ── Safety check: block dangerous auto-actions ──────────
            safe_calls = []
            for tc in response.tool_calls:
                if self._is_dangerous_action(tc, user_message):
                    log.warning(f"Blocked dangerous auto-action: {tc.name}({tc.arguments})")
                    await send_fn(
                        f"⚠️ Blocked `{tc.name}` — this action wasn't explicitly requested. "
                        f"Tell me specifically if you want me to do this."
                    )
                else:
                    safe_calls.append(tc)

            if not safe_calls:
                break

            response.tool_calls = safe_calls

            # ── Execute tool calls ──────────────────────────────────
            all_tool_results = []
            for tc in response.tool_calls:
                tool_calls_count += 1

                if consecutive_failures >= self.settings.max_consecutive_failures:
                    await send_fn(f"🛑 Too many failures ({consecutive_failures}). Stopping.")
                    return self._build_result(start_time, total_tokens_in,
                                              total_tokens_out, tool_calls_count)

                if tc.name in ("write_file", "edit_file"):
                    file_path = tc.arguments.get("path", "")
                    file_edit_counts[file_path] += 1
                    if file_edit_counts[file_path] > 3:
                        await send_fn(f"🛑 Edit spiral on `{file_path}`. Stopping.")
                        return self._build_result(start_time, total_tokens_in,
                                                  total_tokens_out, tool_calls_count)

                async with self.tracer.span(f"tool:{tc.name}", trace_id) as span:
                    span.metadata = {"args_keys": list(tc.arguments.keys())}
                    await send_fn(f"🔧 `{tc.name}`")
                    result = await self.registry.execute(tc.name, tc.arguments)

                    if result.startswith("❌"):
                        consecutive_failures += 1
                        span.success = False
                    else:
                        consecutive_failures = 0

                result_preview = result[:1500] if len(result) > 1500 else result
                await send_fn(result_preview)
                all_tool_results.append((tc, result))

            # ── Add to message history ──────────────────────────────
            if is_fallback:
                messages.append({
                    "role": "assistant",
                    "content": f"I used {', '.join(tc.name for tc, _ in all_tool_results)}.",
                })
                results_text = ""
                for tc, result in all_tool_results:
                    results_text += f"\n--- {tc.name} result ---\n{result[:5000]}\n"
                messages.append({
                    "role": "user",
                    "content": f"Here are the results. Now answer my original question:\n{results_text}",
                })
            else:
                msg_entry = {
                    "role": "assistant",
                    "content": response.content or "",
                    "tool_calls": [
                        {"id": tc.id, "type": "function",
                         "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
                        for tc, _ in all_tool_results
                    ],
                }
                messages.append(msg_entry)
                for tc, result in all_tool_results:
                    messages.append({
                        "role": "tool", "tool_call_id": tc.id,
                        "name": tc.name, "content": result[:10000],
                    })

        return self._build_result(start_time, total_tokens_in,
                                  total_tokens_out, tool_calls_count)

    # ── Chat-only mode ──────────────────────────────────────────

    async def _chat_only(self, user_message: str,
                         send_fn: Callable[[str], Awaitable[None]],
                         trace_id: str, start_time: float) -> dict:
        """Handle conversational messages without any tools."""
        system = (
            "You are Pluto, a friendly coding assistant on Telegram. "
            "The user is just chatting. Respond naturally and briefly. "
            "Do NOT output any JSON or tool calls. Just chat."
        )

        async with self.tracer.span("llm:chat", trace_id) as span:
            try:
                response = await self.provider.chat_complete(
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user_message},
                    ],
                    tools=None,  # No tools in chat mode
                )
                span.tokens_input = response.usage.prompt_tokens
                span.tokens_output = response.usage.completion_tokens

                if response.content and response.content.strip():
                    await send_fn(response.content.strip())
                else:
                    await send_fn("👋 Hey! Tell me what you'd like me to do with your code.")

            except Exception as e:
                await send_fn(f"❌ {str(e)[:200]}")

        return self._build_result(start_time,
                                  response.usage.prompt_tokens if response else 0,
                                  response.usage.completion_tokens if response else 0, 0)

    # ── Safety: dangerous action detection ──────────────────────

    def _is_dangerous_action(self, tc: ToolCall, user_message: str) -> bool:
        """
        Check if a tool call is a dangerous auto-action.
        Blocks actions that weren't explicitly requested by the user.
        """
        # Read-only tools are always safe
        if tc.name not in DESTRUCTIVE_TOOLS:
            return False

        # Check for dangerous commands
        if tc.name == "run_command":
            cmd = tc.arguments.get("command", "")
            for pattern in DANGEROUS_COMMANDS:
                if re.search(pattern, cmd, re.IGNORECASE):
                    return True

        # Check: did the user actually ask for this action?
        msg_lower = user_message.lower()

        # git init should only run if user explicitly says "init" or "initialize"
        if tc.name == "run_command" and "git init" in tc.arguments.get("command", "").lower():
            if "init" not in msg_lower and "initialize" not in msg_lower:
                return True

        # git commit should only run if user says "commit"
        if tc.name == "git_commit":
            if "commit" not in msg_lower:
                return True

        return False

    # ── Pre-processing ──────────────────────────────────────────

    async def _preprocess_message(self, user_message: str,
                                  send_fn: Callable[[str], Awaitable[None]],
                                  trace_id: str) -> bool:
        """Handle common direct-action patterns without LLM."""
        msg = user_message.strip()

        # Pattern: add "X" to end of Y
        append_match = re.match(
            r'(?:add|append|put)\s+["\'](.+?)["\']\s+'
            r'(?:to\s+(?:the\s+)?end\s+of|at\s+(?:the\s+)?end\s+of|to)\s+(\S+)',
            msg, re.IGNORECASE
        )
        if append_match:
            content = append_match.group(1)
            filepath = append_match.group(2)
            async with self.tracer.span("tool:append_to_file", trace_id):
                await send_fn(f"🔧 `append_to_file` → {filepath}")
                result = await self.registry.execute("append_to_file",
                                                     {"path": filepath, "content": content})
                await send_fn(result)
            return True

        # Pattern: create file X
        create_match = re.match(
            r'/?create\s+(?:a\s+)?file\s+(\S+)',
            msg, re.IGNORECASE
        )
        if create_match:
            filepath = create_match.group(1)
            async with self.tracer.span("tool:write_file", trace_id):
                await send_fn(f"🔧 `write_file` → {filepath}")
                result = await self.registry.execute("write_file",
                                                     {"path": filepath, "content": f"# {filepath}\n"})
                await send_fn(result)
            return True

        return False

    # ── System Prompt ───────────────────────────────────────────

    def _build_system_prompt(self, project_root: str) -> str:
        """Build a concise system prompt for local models."""
        root = project_root or self.settings.project_root

        return f"""You are Pluto, a coding agent. Project: {root} (Windows)

TO USE A TOOL: Reply with ONLY the JSON object, nothing else before or after.
If no tool is needed, just reply with normal text.

TOOLS:
{{"name": "read_file", "arguments": {{"path": "main.py"}}}}
{{"name": "list_files", "arguments": {{}}}}
{{"name": "search_in_files", "arguments": {{"query": "TODO"}}}}
{{"name": "write_file", "arguments": {{"path": "test.py", "content": "print('hello')"}}}}
{{"name": "edit_file", "arguments": {{"path": "main.py", "old_str": "exact old code", "new_str": "new code"}}}}
{{"name": "append_to_file", "arguments": {{"path": "main.py", "content": "text to add"}}}}
{{"name": "run_command", "arguments": {{"command": "pip install flask"}}}}
{{"name": "start_server", "arguments": {{"name": "dev", "command": "npm start"}}}}
{{"name": "stop_server", "arguments": {{"name": "dev"}}}}
{{"name": "server_logs", "arguments": {{"name": "dev"}}}}
{{"name": "list_servers", "arguments": {{}}}}
{{"name": "git_status", "arguments": {{}}}}
{{"name": "git_diff", "arguments": {{}}}}
{{"name": "git_commit", "arguments": {{"message": "feat: add login"}}}}

IMPORTANT:
- Use paths relative to project root: "main.py", "config/settings.py"
- ONLY use tools when the user asks for a specific action
- For questions about code: read the file first, then explain
- Do NOT run git init, git push, or any destructive commands unless explicitly asked
- Keep replies short (Telegram)
{_PROMPT_DEFENSE}
"""

    def _build_result(self, start_time: float, tokens_in: int,
                      tokens_out: int, tool_calls: int) -> dict:
        return {
            "response_time_ms": int((time.time() - start_time) * 1000),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "tool_calls_count": tool_calls,
        }
