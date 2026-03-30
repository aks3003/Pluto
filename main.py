#!/usr/bin/env python3
"""
Pluto v2 — Main Entry Point.

Handles:
- Config validation with clear error messages
- Database initialization + migration
- Crash recovery (orphaned servers, interrupted tasks)
- Bot + API startup
- Graceful shutdown (signal handlers, process cleanup)
- --check smoke test mode
"""

import os
import sys
import signal
import asyncio
import logging
import argparse
from pathlib import Path

# ── Logging Setup ────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("pluto.log", encoding="utf-8"),
    ]
)
log = logging.getLogger("pluto")


async def run_check(settings) -> bool:
    """
    Full pipeline smoke test.
    Tests: config, database, provider API, indexer, git, telegram.
    """
    from db.store import Store
    from providers import get_provider

    print("\n🔍 Pluto v2 — Smoke Test\n")
    all_ok = True

    # [1/6] Config
    print("[1/6] Config ", end="")
    errors = settings.validate()
    if errors:
        print(f"❌\n  " + "\n  ".join(errors))
        all_ok = False
    else:
        print(f"✅ Valid (provider={settings.ai_provider}, model={settings.ai_model})")

    # [2/6] Database
    print("[2/6] Database ", end="")
    try:
        settings.ensure_dirs()
        store = Store(settings.db_path)
        await store.connect()
        version = await store.fetch_val("SELECT value FROM meta WHERE key='schema_version'")
        print(f"✅ Connected, schema v{version}, WAL mode")
        await store.close()
    except Exception as e:
        print(f"❌ {e}")
        all_ok = False

    # [3/6] Provider API
    print("[3/6] Provider API ", end="")
    if not settings.ai_api_key and settings.ai_provider != "ollama":
        print("⏭ Skipped (no API key)")
    else:
        try:
            provider = get_provider(settings)
            ok = await provider.health_check()
            if ok:
                print(f"✅ {settings.ai_provider} responded")
            else:
                print(f"❌ {settings.ai_provider} health check failed")
                all_ok = False
        except Exception as e:
            print(f"❌ {e}")
            all_ok = False

    # [4/6] Git
    print("[4/6] Git ", end="")
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "status", "--short",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=settings.project_root,
        )
        _, stderr = await proc.communicate()
        if proc.returncode == 0:
            print("✅ git works")
        elif b"not a git repository" in stderr:
            print("⚠️ Not a git repository (optional, but recommended)")
        else:
            print(f"❌ git error: {stderr.decode()[:100]}")
            all_ok = False
    except FileNotFoundError:
        print("⚠️ git not found (optional)")
    except Exception as e:
        print(f"❌ {e}")
        all_ok = False

    # [5/6] Telegram
    print("[5/6] Telegram ", end="")
    if not settings.telegram_token:
        print("⏭ Skipped (no token)")
    else:
        try:
            import httpx
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    f"https://api.telegram.org/bot{settings.telegram_token}/getMe",
                    timeout=10,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    bot_name = data.get("result", {}).get("username", "unknown")
                    print(f"✅ Bot: @{bot_name}")
                else:
                    print(f"❌ Telegram API returned {resp.status_code}")
                    all_ok = False
        except Exception as e:
            print(f"❌ {e}")
            all_ok = False

    # [6/6] Project Structure
    print("[6/6] Project ", end="")
    root = Path(settings.project_root)
    if root.exists():
        files = list(root.rglob("*"))
        file_count = len([f for f in files if f.is_file()])
        print(f"✅ {file_count} files in {settings.project_root}")
    else:
        print(f"❌ Project root doesn't exist: {settings.project_root}")
        all_ok = False

    # Result
    print()
    if all_ok:
        print("✅ All checks passed — ready to start: python main.py\n")
    else:
        print("❌ Some checks failed — fix the issues above\n")

    return all_ok


async def run_agent():
    """Main async entry point — starts bot + API server."""
    from config.settings import Settings
    from db.store import Store
    from providers import get_provider
    from security.sandbox import Sandbox
    from security.secrets_scanner import SecretsScanner
    from tools.registry import build_registry
    from tools.server_ops import cleanup_orphaned_servers
    from observability.tracer import Tracer
    from agent.loop import AgentLoop
    from bot.handlers import BotHandlers
    from api.server import create_app

    # ── Step 1: Load & validate config ──────────────────────────
    settings = Settings.load()
    errors = settings.validate()

    if errors:
        print("\n❌ Configuration errors:\n")
        for err in errors:
            print(f"  • {err}")
        print("\n💡 Set environment variables:")
        print("  set AI_API_KEY=your_key          (from console.mistral.ai)")
        print("  set TELEGRAM_TOKEN=your_token    (from @BotFather)")
        print("  set ALLOWED_USER_IDS=123456789   (your Telegram ID)")
        print("  set PROJECT_ROOT=C:\\path\\to\\project")
        print("\nThen run: python main.py\n")
        sys.exit(1)

    settings.ensure_dirs()
    log.info("\n" + settings.print_config())

    # ── Step 2: Initialize database ─────────────────────────────
    store = Store(settings.db_path)
    await store.connect()

    # ── Step 3: Crash recovery — orphaned servers ───────────────
    cleaned = await cleanup_orphaned_servers(store)
    if cleaned:
        log.info(f"Cleaned up {cleaned} orphaned server(s) from last run")

    # ── Step 4: Initialize components ───────────────────────────
    provider = get_provider(settings)
    sandbox = Sandbox(settings.project_root)
    secrets_scanner = SecretsScanner()
    tracer = Tracer(store)
    await tracer.load_daily_usage()

    registry = build_registry(sandbox, store, secrets_scanner)
    agent_loop = AgentLoop(provider, registry, tracer, settings, store)

    # ── Step 5: Start API server ────────────────────────────────
    api_app = create_app(store, settings)

    import uvicorn
    api_config = uvicorn.Config(
        api_app, host="127.0.0.1", port=7777,
        log_level="warning"
    )
    api_server = uvicorn.Server(api_config)
    api_task = asyncio.create_task(api_server.serve())
    log.info("📡 API server started at http://127.0.0.1:7777")
    log.info("📊 Dashboard at http://127.0.0.1:7777/dashboard")

    # ── Step 6: Start Telegram bot ──────────────────────────────
    bot = BotHandlers(settings, agent_loop, store, tracer)
    app = bot.build_app()

    log.info("🚀 Pluto v2 ready — listening for Telegram messages")
    log.info(f"📁 Project: {settings.project_root}")
    log.info(f"🤖 Provider: {settings.ai_provider}/{settings.ai_model}")

    try:
        # Run bot (blocking — handles its own event loop)
        await app.initialize()
        await app.start()
        await app.updater.start_polling(drop_pending_updates=True)

        # Wait until shutdown signal
        stop_event = asyncio.Event()

        def _signal_handler():
            stop_event.set()

        loop = asyncio.get_event_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _signal_handler)
            except NotImplementedError:
                # Windows doesn't support add_signal_handler
                signal.signal(sig, lambda s, f: _signal_handler())

        await stop_event.wait()

    except KeyboardInterrupt:
        log.info("Keyboard interrupt received")
    finally:
        # ── Graceful shutdown ───────────────────────────────────
        log.info("Shutting down...")

        # Stop bot
        try:
            await app.updater.stop()
            await app.stop()
            await app.shutdown()
        except Exception as e:
            log.warning(f"Bot shutdown error: {e}")

        # Stop API
        api_server.should_exit = True
        try:
            await asyncio.wait_for(api_task, timeout=5)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass

        # Close database
        await store.close()

        log.info("👋 Pluto v2 stopped")


def main():
    """Entry point."""
    parser = argparse.ArgumentParser(description="Pluto v2 — Coding Agent")
    parser.add_argument(
        "--check", action="store_true",
        help="Run smoke test to verify configuration"
    )
    args = parser.parse_args()

    if args.check:
        from config.settings import Settings
        settings = Settings.load()
        result = asyncio.run(run_check(settings))
        sys.exit(0 if result else 1)
    else:
        try:
            asyncio.run(run_agent())
        except KeyboardInterrupt:
            print("\n👋 Bye!")


if __name__ == "__main__":
    main()
