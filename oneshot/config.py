"""Tiny .env loader + paths. No python-dotenv dependency.

Secrets live in ./.env (gitignored). We never export ANTHROPIC_API_KEY —
there isn't one; ranking runs on your Claude Code subscription.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

STATE_DIR = Path.home() / ".oneshot"
TOKEN_FILE = STATE_DIR / "ig_token.json"

# The rolling inbox folder (where you drop photos). Per-account, so it's
# configurable via the ONESHOT_PHOTOS_DIR env var; this is just the default.
DEFAULT_PHOTOS_DIR = "~/oneshot-photos"


def photos_dir() -> str:
    """The inbox folder as a string (unexpanded, so help text stays readable).

    Override per account with the ONESHOT_PHOTOS_DIR env var; callers expanduser().
    """
    return os.environ.get("ONESHOT_PHOTOS_DIR", DEFAULT_PHOTOS_DIR)


def load_env(path: Path | str = ".env") -> dict[str, str]:
    """Parse a KEY=VALUE .env file. Missing file -> empty dict. os.environ wins."""
    values: dict[str, str] = {}
    p = Path(path)
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            values[key.strip()] = val.strip().strip('"').strip("'")
    for key in ("IG_USER_ID", "IG_ACCESS_TOKEN"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values


@dataclass
class IGConfig:
    user_id: str
    access_token: str

    @classmethod
    def from_env(cls, env: dict[str, str]) -> "IGConfig":
        missing = [k for k in ("IG_USER_ID", "IG_ACCESS_TOKEN") if not env.get(k)]
        if missing:
            raise SystemExit(
                "Missing Instagram config in .env: " + ", ".join(missing) +
                "\nSee .env.example and README (Instagram auth, one time)."
            )
        return cls(user_id=env["IG_USER_ID"], access_token=env["IG_ACCESS_TOKEN"])
