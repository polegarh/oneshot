from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_FENCE = re.compile(r"^```[a-zA-Z]*\n|\n```$")


@dataclass(frozen=True)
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
        return cls(env["IG_USER_ID"], env["IG_ACCESS_TOKEN"])


@dataclass
class Token:
    access_token: str
    obtained_at: datetime

    def age_days(self, now: datetime) -> float:
        return (now - self.obtained_at).total_seconds() / 86400


@dataclass
class Verdict:
    winner: str
    caption: str
    reasoning: str
    ranked: list[dict]
    queue: list[dict]
    raw: dict

    @classmethod
    def parse(cls, text: str) -> "Verdict":
        cleaned = _FENCE.sub("", text.strip()).strip()
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError as e:
            raise ValueError(f"verdict is not valid JSON: {e}") from e
        for key in ("winner", "caption"):
            if not data.get(key):
                raise ValueError(f"verdict missing required field: {key!r}")
        return cls(
            winner=str(data["winner"]).strip(),
            caption=str(data["caption"]).strip(),
            reasoning=str(data.get("reasoning", "")).strip(),
            ranked=list(data.get("ranked", [])),
            queue=list(data.get("queue", [])),
            raw=data,
        )

    @classmethod
    def load(cls, path: Path) -> "Verdict":
        return cls.parse(Path(path).read_text())


@dataclass
class QueueEntry:
    file: str
    caption: str
    capture_date: str | None = None
    score: float | None = None
    enqueued_at: str | None = None
    near_dupe_of: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "QueueEntry":
        return cls(
            file=d["file"],
            caption=d.get("caption", ""),
            capture_date=d.get("capture_date"),
            score=d.get("score"),
            enqueued_at=d.get("enqueued_at"),
            near_dupe_of=d.get("near_dupe_of"),
        )

    def to_dict(self) -> dict:
        d = {
            "file": self.file,
            "capture_date": self.capture_date,
            "score": self.score,
            "caption": self.caption,
            "enqueued_at": self.enqueued_at,
        }
        if self.near_dupe_of:
            d["near_dupe_of"] = self.near_dupe_of
        return d
