"""Settings loaded from .env with python-dotenv. Secret values are never printed."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# Sonnet 5.5 list prices, USD per million tokens (from the project brief).
PRICE_INPUT_PER_M = 2.0
PRICE_OUTPUT_PER_M = 10.0


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    return input_tokens / 1e6 * PRICE_INPUT_PER_M + output_tokens / 1e6 * PRICE_OUTPUT_PER_M


@dataclass
class Settings:
    anthropic_api_key: str = field(default_factory=lambda: os.environ.get("ANTHROPIC_API_KEY", ""), repr=False)
    github_token: str = field(default_factory=lambda: os.environ.get("GITHUB_TOKEN", ""), repr=False)
    github_owner: str = field(default_factory=lambda: os.environ.get("GITHUB_OWNER", "shiwi2811"))
    github_repo: str = field(default_factory=lambda: os.environ.get("GITHUB_REPO", "prism-testbed"))
    claude_model: str = field(default_factory=lambda: os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5"))
    claude_temperature: float = field(default_factory=lambda: float(os.environ.get("CLAUDE_TEMPERATURE", "0")))
    claude_effort: str = field(default_factory=lambda: os.environ.get("CLAUDE_EFFORT", "medium"))
    run_token_budget: int = field(default_factory=lambda: int(os.environ.get("RUN_TOKEN_BUDGET", "200000")))
    chunk_token_limit: int = field(default_factory=lambda: int(os.environ.get("CHUNK_TOKEN_LIMIT", "12000")))
    max_bench_usd: float = field(default_factory=lambda: float(os.environ.get("MAX_BENCH_USD", "8")))
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("PRISM_DATA_DIR", ROOT / "data")))
    api_url: str = field(default_factory=lambda: os.environ.get("PRISM_API_URL", "http://127.0.0.1:8000"))

    @property
    def repo_full_name(self) -> str:
        return f"{self.github_owner}/{self.github_repo}"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "prism.db"

    @property
    def trace_dir(self) -> Path:
        return self.data_dir / "traces"

    @property
    def workspace_dir(self) -> Path:
        return self.data_dir / "workspaces"

    def secrets(self) -> list[str]:
        """Secret values that must be redacted wherever they appear."""
        return [s for s in (self.anthropic_api_key, self.github_token) if s]


def get_settings() -> Settings:
    return Settings()
