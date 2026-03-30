"""
Telegram Bot Handlers — Auth-gated message routing.

Features:
- User authentication (ALLOWED_USER_IDS)
- Per-user session isolation
- Typing indicators
- Command routing (/start, /status, /analytics, /stopall, /undo)
- Message truncation for Telegram's 4096 char limit
"""

import logging
import asyncio
from typing import Optional

from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

log = logging.getLogger("pluto.bot")

# Per-user lock to prevent concurrent agent runs
_user_locks: dict[int, asyncio.Lock] = {}


def _get_user_lock(user_id: int) -> asyncio.Lock:
    """Get or create a per-user lock for session isolation."""
    if user_id not in _user_locks:
        _user_locks[user_id] = asyncio.Lock()
    return _user_locks[user_id]


class BotHandlers:
    """
    Telegram bot handler setup.
    
    Wires up all commands and messages to the agent loop.
    """

    def __init__(self, settings, agent_loop, store, tracer):
        self.settings = settings
        self.agent_loop = agent_loop
        self.store = store
        self.tracer = tracer

    def _authorized(self, user_id: int) -> bool:
        """Check if user is authorized."""
        return user_id in self.settings.allowed_user_ids

    async def _send_safe(self, update: Update, text: str) -> None:
        """Send a message, handling Telegram's limits."""
        if not text or not text.strip():
            return

        # Telegram limit: 4096 chars
        MAX_MSG = 4000

        if len(text) <= MAX_MSG:
            try:
                await update.message.reply_text(text, parse_mode="Markdown")
            except Exception:
                # Fallback: send without Markdown (parsing might fail)
                try:
                    await update.message.reply_text(text)
                except Exception as e:
                    log.error(f"Failed to send message: {e}")
        else:
            # Split into chunks
            chunks = [text[i:i + MAX_MSG] for i in range(0, len(text), MAX_MSG)]
            for i, chunk in enumerate(chunks):
                suffix = f"\n\n_(Page {i+1}/{len(chunks)})_" if len(chunks) > 1 else ""
                try:
                    await update.message.reply_text(
                        chunk + suffix, parse_mode="Markdown"
                    )
                except Exception:
                    await update.message.reply_text(chunk + suffix)

    # ── Command Handlers ────────────────────────────────────────

    async def cmd_start(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        """Handle /start command."""
        user = update.effective_user
        if not self._authorized(user.id):
            await update.message.reply_text("⛔ Unauthorized.")
            log.warning(f"Blocked user {user.id} ({user.username})")
            return

        await update.message.reply_text(
            "🚀 *Pluto v2 — Coding Agent*\n\n"
            "I can read, write, and manage your codebase via Telegram.\n\n"
            "*What I can do:*\n"
            "• Read, write & edit code files (with verification)\n"
            "• Run shell commands (git, npm, pip, tests)\n"
            "• Start, stop & monitor dev servers\n"
            "• Search across your codebase\n"
            "• Auto-commit with conventional messages\n\n"
            f"📁 Project: `{self.settings.project_root}`\n"
            f"🤖 Provider: `{self.settings.ai_provider}/{self.settings.ai_model}`\n\n"
            "*Commands:*\n"
            "• /status — running servers\n"
            "• /analytics — today's activity\n"
            "• /stopall — stop all servers\n\n"
            "*Try:*\n"
            "• _Start the dev server_\n"
            "• _Fix the bug in app.py_\n"
            "• _Run tests and fix any failures_\n"
            "• _Show me the project structure_",
            parse_mode="Markdown"
        )

    async def cmd_status(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        """Handle /status command."""
        if not self._authorized(update.effective_user.id):
            await update.message.reply_text("⛔ Unauthorized.")
            return

        from tools.server_ops import tool_list_servers
        status = await tool_list_servers()
        await self._send_safe(update, status)

    async def cmd_analytics(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        """Handle /analytics command."""
        if not self._authorized(update.effective_user.id):
            await update.message.reply_text("⛔ Unauthorized.")
            return

        try:
            # Get today's stats from DB
            messages_today = await self.store.fetch_val(
                "SELECT COUNT(*) FROM messages WHERE date(ts) = date('now')"
            ) or 0
            tokens_today = await self.store.get_daily_token_usage()
            avg_response = await self.store.fetch_val(
                "SELECT AVG(response_time_ms) FROM messages WHERE date(ts) = date('now')"
            ) or 0
            events_today = await self.store.fetch_val(
                "SELECT COUNT(*) FROM events WHERE date(ts) = date('now')"
            ) or 0

            text = (
                "📊 *Today's Analytics*\n\n"
                f"💬 Messages: {messages_today}\n"
                f"🔧 Events: {events_today}\n"
                f"📝 Tokens used: {tokens_today:,}\n"
                f"⏱️ Avg response: {int(avg_response)}ms\n"
                f"💰 Estimated cost: ${self.tracer.daily_cost:.4f}"
            )

            budget = self.settings.daily_token_budget
            if budget > 0:
                pct = min(100, int(tokens_today / budget * 100))
                text += f"\n📈 Budget: {pct}% ({tokens_today:,}/{budget:,})"

            await self._send_safe(update, text)
        except Exception as e:
            await update.message.reply_text(f"❌ Analytics error: {e}")

    async def cmd_stopall(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        """Handle /stopall command."""
        if not self._authorized(update.effective_user.id):
            await update.message.reply_text("⛔ Unauthorized.")
            return

        from tools.server_ops import _running_processes, tool_stop_server
        if not _running_processes:
            await update.message.reply_text("No running processes.")
            return

        names = list(_running_processes.keys())
        for name in names:
            await tool_stop_server(name, self.store)

        await update.message.reply_text(
            f"🛑 Stopped {len(names)} process(es): {', '.join(names)}"
        )

    # ── Message Handler ─────────────────────────────────────────

    async def handle_message(self, update: Update,
                             ctx: ContextTypes.DEFAULT_TYPE):
        """Handle incoming text messages — route to agent loop."""
        user = update.effective_user
        if not self._authorized(user.id):
            await update.message.reply_text("⛔ Unauthorized.")
            log.warning(f"Blocked user {user.id} ({user.username})")
            return

        text = update.message.text
        if not text:
            return

        log.info(f"{user.username}: {text[:100]}")

        # Per-user lock — prevent concurrent agent runs
        lock = _get_user_lock(user.id)
        if lock.locked():
            await update.message.reply_text(
                "⏳ I'm still working on your previous request. "
                "Please wait for it to finish."
            )
            return

        async with lock:
            # Show typing indicator
            await ctx.bot.send_chat_action(
                chat_id=update.effective_chat.id,
                action="typing"
            )

            # Sender function for the agent
            async def send(content: str):
                await self._send_safe(update, content)

            try:
                result = await self.agent_loop.run(text, send)

                # Log message
                await self.store.log_message(
                    user_id=str(user.id),
                    user_name=user.username or str(user.id),
                    message=text,
                    response_time_ms=result.get("response_time_ms", 0),
                    tokens_in=result.get("tokens_in", 0),
                    tokens_out=result.get("tokens_out", 0),
                    provider=self.settings.ai_provider,
                    model=self.settings.ai_model,
                )

            except Exception as e:
                log.error(f"Agent error: {e}", exc_info=True)
                await update.message.reply_text(
                    f"❌ Agent error:\n`{str(e)[:400]}`",
                    parse_mode="Markdown"
                )

    # ── Build Application ───────────────────────────────────────

    def build_app(self):
        """Build and return the Telegram application."""
        app = ApplicationBuilder().token(self.settings.telegram_token).build()

        app.add_handler(CommandHandler("start", self.cmd_start))
        app.add_handler(CommandHandler("status", self.cmd_status))
        app.add_handler(CommandHandler("analytics", self.cmd_analytics))
        app.add_handler(CommandHandler("stopall", self.cmd_stopall))
        app.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_message)
        )

        return app
