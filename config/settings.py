"""
Pluto Configuration — Pydantic-validated settings.

All config from env vars. Fails fast with clear errors.
Auto-detects OS for cross-platform compatibility.
"""

import os
import sys
import platform
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Settings:
    """Immutable, validated application settings."""

    # ── AI Provider ─────────────────────────────────────────────
    ai_provider: str = "mistral"          # mistral | openai | ollama
    ai_model: str = "devstral-small-latest"
    ai_api_key: str = ""
    ai_base_url: str = ""                 # For openai-compat (Groq, DeepSeek, etc.)
    ai_providers_chain: list[str] = field(default_factory=lambda: [])  # Failover: "mistral,openai"

    # ── Telegram ────────────────────────────────────────────────
    telegram_token: str = ""
    allowed_user_ids: list[int] = field(default_factory=list)

    # ── Project ─────────────────────────────────────────────────
    project_root: str = ""
    db_path: str = ""                     # Auto-set to .pluto/pluto.db

    # ── Budget & Limits ─────────────────────────────────────────
    daily_token_budget: int = 0           # 0 = unlimited
    max_tool_rounds: int = 25
    max_retries_per_step: int = 3
    max_consecutive_failures: int = 5
    command_timeout: int = 120            # seconds
    command_output_limit: int = 50_000    # bytes

    # ── Platform Detection ──────────────────────────────────────
    is_windows: bool = False
    shell_cmd: str = "/bin/bash"

    # ── Derived ─────────────────────────────────────────────────
    pluto_dir: str = ""                   # .pluto/ inside project root

    @classmethod
    def load(cls) -> "Settings":
        """Load settings from .env file + environment variables."""

        # Load .env file if it exists (env vars override .env values)
        cls._load_dotenv()

        s = cls()

        # ── AI Provider ─────────────────────────────────────────
        s.ai_provider = os.getenv("AI_PROVIDER", "mistral").lower().strip()
        s.ai_model = os.getenv("AI_MODEL", "devstral-small-latest").strip()
        s.ai_api_key = os.getenv("AI_API_KEY", os.getenv("MISTRAL_API_KEY", "")).strip()
        s.ai_base_url = os.getenv("AI_BASE_URL", "").strip()

        # Default OpenAI base URL if provider is openai and no base URL set
        if s.ai_provider == "openai" and not s.ai_base_url:
            s.ai_base_url = "https://api.openai.com/v1"

        # Failover chain: "mistral,openai" → ["mistral", "openai"]
        chain_str = os.getenv("AI_PROVIDERS_CHAIN", "").strip()
        s.ai_providers_chain = [p.strip() for p in chain_str.split(",") if p.strip()] if chain_str else [s.ai_provider]

        # ── Telegram ────────────────────────────────────────────
        s.telegram_token = os.getenv("TELEGRAM_TOKEN", "").strip()
        user_ids_str = os.getenv("ALLOWED_USER_IDS", "").strip()
        s.allowed_user_ids = [
            int(uid.strip()) for uid in user_ids_str.split(",")
            if uid.strip() and uid.strip() != "0"
        ]

        # ── Project ─────────────────────────────────────────────
        s.project_root = os.getenv(
            "PROJECT_ROOT",
            str(Path.home() / "projects")
        ).strip()

        # ── Platform ────────────────────────────────────────────
        s.is_windows = platform.system() == "Windows"
        s.shell_cmd = "cmd.exe" if s.is_windows else os.getenv("SHELL", "/bin/bash")

        # ── Derived paths ───────────────────────────────────────
        s.pluto_dir = str(Path(s.project_root) / ".pluto")
        s.db_path = os.getenv("DB_PATH", str(Path(s.pluto_dir) / "pluto.db"))

        # ── Budget ──────────────────────────────────────────────
        s.daily_token_budget = int(os.getenv("DAILY_TOKEN_BUDGET", "0"))
        s.max_tool_rounds = int(os.getenv("MAX_TOOL_ROUNDS", "25"))
        s.command_timeout = int(os.getenv("COMMAND_TIMEOUT", "120"))

        return s

    def validate(self) -> list[str]:
        """
        Validate settings. Returns list of error messages.
        Empty list = all good.
        """
        errors = []

        # Provider validation
        valid_providers = ("mistral", "openai", "ollama")
        if self.ai_provider not in valid_providers:
            errors.append(
                f"AI_PROVIDER must be one of {valid_providers}, got '{self.ai_provider}'"
            )

        # API key check (not required for ollama)
        if self.ai_provider != "ollama" and not self.ai_api_key:
            errors.append(
                f"AI_API_KEY required for provider '{self.ai_provider}'. "
                f"Set AI_API_KEY or MISTRAL_API_KEY env var."
            )

        # OpenAI-compat: validate that base_url exists
        if self.ai_provider == "openai" and not self.ai_base_url:
            errors.append(
                "AI_BASE_URL required for OpenAI provider when not using the official API."
            )

        # Telegram validation
        if not self.telegram_token:
            errors.append("TELEGRAM_TOKEN is required. Get one from @BotFather on Telegram.")

        # Security: user IDs required
        if not self.allowed_user_ids:
            errors.append(
                "ALLOWED_USER_IDS is required for security. "
                "Set to your Telegram user ID(s). "
                "Send /start to @userinfobot to get your ID."
            )

        # Project root exists
        if not Path(self.project_root).exists():
            errors.append(f"PROJECT_ROOT does not exist: {self.project_root}")

        return errors

    def ensure_dirs(self) -> None:
        """Create necessary directories."""
        Path(self.pluto_dir).mkdir(parents=True, exist_ok=True)

    def print_config(self) -> str:
        """Pretty print config (with secrets masked)."""
        masked_key = (self.ai_api_key[:4] + "..." + self.ai_api_key[-4:]) if len(self.ai_api_key) > 8 else "***"
        masked_token = (self.telegram_token[:4] + "..." + self.telegram_token[-4:]) if len(self.telegram_token) > 8 else "***"

        return (
            f"┌─── Pluto v2 Configuration ───────────────────┐\n"
            f"│ Provider:    {self.ai_provider:<32s} │\n"
            f"│ Model:       {self.ai_model:<32s} │\n"
            f"│ API Key:     {masked_key:<32s} │\n"
            f"│ Base URL:    {(self.ai_base_url or '(default)'):<32s} │\n"
            f"│ Failover:    {', '.join(self.ai_providers_chain):<32s} │\n"
            f"│ Telegram:    {masked_token:<32s} │\n"
            f"│ Users:       {str(self.allowed_user_ids):<32s} │\n"
            f"│ Project:     {self.project_root:<32s} │\n"
            f"│ DB:          {self.db_path:<32s} │\n"
            f"│ Platform:    {'Windows' if self.is_windows else 'Unix':<32s} │\n"
            f"│ Budget:      {str(self.daily_token_budget or 'unlimited'):<32s} │\n"
            f"└──────────────────────────────────────────────┘"
        )


    @staticmethod
    def _load_dotenv():
        """
        Load .env file into os.environ (without requiring python-dotenv).
        Looks for .env in the Pluto project directory.
        Existing env vars are NOT overwritten (system env takes priority).
        """
        # Find .env relative to this file's location (config/ → parent = Pluto/)
        env_file = Path(__file__).parent.parent / ".env"

        if not env_file.exists():
            return

        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            # Skip comments and empty lines
            if not line or line.startswith("#"):
                continue
            # Parse KEY=VALUE
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            # Remove surrounding quotes
            if (value.startswith('"') and value.endswith('"')) or \
               (value.startswith("'") and value.endswith("'")):
                value = value[1:-1]
            # Don't overwrite existing env vars
            if key not in os.environ:
                os.environ[key] = value


# Module-level singleton
_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """Get or create the global settings singleton."""
    global _settings
    if _settings is None:
        _settings = Settings.load()
    return _settings
