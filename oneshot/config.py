from __future__ import annotations

import os
from pathlib import Path

STATE_DIR = Path.home() / ".oneshot"
TOKEN_FILE = STATE_DIR / "ig_token.json"
DEFAULT_PHOTOS_DIR = "~/oneshot-photos"


def photos_dir() -> str:
    return os.environ.get("ONESHOT_PHOTOS_DIR", DEFAULT_PHOTOS_DIR)


def load_env(path: Path | str = ".env") -> dict[str, str]:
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
        if os.environ.get(key):                      # a real env var overrides the file
            values[key] = os.environ[key]
    return values
