from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

STATE_DIR = Path.home() / ".oneshot"
TOKEN_FILE = STATE_DIR / "ig_token.json"
DEFAULT_PHOTOS_DIR = "~/oneshot-photos"


def photos_dir() -> str:
    return os.environ.get("ONESHOT_PHOTOS_DIR", DEFAULT_PHOTOS_DIR)


DEFAULT_ENV = ".env"


@dataclass(frozen=True)
class CredentialScope:
    """Every source of Instagram credentials, decided once.

    There were THREE, parameterised independently: the --env file, a process
    environment variable that silently overrode it, and a stored token at
    ~/.oneshot/ig_token.json that ignored both. Naming the file scoped one of the
    three, so a run pointed at a scratch folder with a scratch .env still put the
    LIVE token on the wire — a refusal that LOOKS like isolation and is not, which
    is worse than no rule, because the next person stops checking.

    Three sources that have to agree is the same defect as the photo folder and
    the credentials being parameterised apart. That gap is the incident, so this
    is one object and every source reads from it.
    """

    env_path: str
    allow_process_env: bool
    #: None means this run may neither READ nor WRITE the shared token store.
    #: Both directions matter: TokenStore.load() saves its bootstrap when the file
    #: is absent, so an unscoped scratch run also writes a placeholder OVER the
    #: real token. The leak runs both ways.
    token_path: Path | None

    @classmethod
    def live(cls) -> "CredentialScope":
        """The scheduler's scope: the default folder's own pairing."""
        return cls(DEFAULT_ENV, allow_process_env=True, token_path=TOKEN_FILE)

    @classmethod
    def named(cls, env_path: str) -> "CredentialScope":
        """Credentials named out loud, and nothing else. A caller that says where
        its credentials come from is stating the WHOLE answer, not the first of
        three."""
        return cls(env_path, allow_process_env=False, token_path=None)

    def values(self) -> dict[str, str]:
        return load_env(self.env_path, allow_process_env=self.allow_process_env)


def load_env(path: Path | str = DEFAULT_ENV, *, allow_process_env: bool = True) -> dict[str, str]:
    values: dict[str, str] = {}
    p = Path(path)
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            values[key.strip()] = val.strip().strip('"').strip("'")
    if allow_process_env:
        for key in ("IG_USER_ID", "IG_ACCESS_TOKEN"):
            if os.environ.get(key):                  # a real env var overrides the file
                values[key] = os.environ[key]
    return values
