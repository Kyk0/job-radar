"""Settings from environment variables, with .env as a fallback."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VAR = Path(os.environ.get("JR_VAR", ROOT / "var"))


def _load_dotenv() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip('"'))


@dataclass(frozen=True)
class Settings:
    pg_host: str
    pg_port: int
    pg_user: str
    pg_password: str
    pg_db: str
    user_agent: str
    api_port: int
    disk_min_free_gb: float
    var_max_gb: float
    agent_cli: str
    agent_model: str

    @property
    def dsn(self) -> str:
        return (
            f"postgresql://{self.pg_user}:{self.pg_password}"
            f"@{self.pg_host}:{self.pg_port}/{self.pg_db}"
        )


def load_settings() -> Settings:
    _load_dotenv()
    env = os.environ
    return Settings(
        pg_host=env.get("JR_PG_HOST", "127.0.0.1"),
        pg_port=int(env.get("JR_PG_PORT", "54329")),
        pg_user=env.get("JR_PG_USER", "jobradar"),
        pg_password=env.get("JR_PG_PASSWORD", ""),
        pg_db=env.get("JR_PG_DB", "jobradar"),
        user_agent=env.get("JR_USER_AGENT", "JobRadar/0.1"),
        api_port=int(env.get("JR_API_PORT", "8090")),
        disk_min_free_gb=float(env.get("JR_DISK_MIN_FREE_GB", "20")),
        var_max_gb=float(env.get("JR_VAR_MAX_GB", "14")),
        agent_cli=env.get("JR_AGENT_CLI", ""),
        agent_model=env.get("JR_AGENT_MODEL", ""),
    )


settings = load_settings()
