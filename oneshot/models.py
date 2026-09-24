from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

_FENCE = re.compile(r"^```[a-zA-Z]*\n|\n```$")

IG_CAPTION_MAX = 2200
MAX_CAROUSEL_ITEMS = 10


def one_paragraph(text: str, limit: int = IG_CAPTION_MAX) -> str:
    """Instagram renders a caption as one run of text, so the ringmaster
    paragraph is collapsed to a single paragraph and clamped to the 2200
    characters Instagram accepts."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit - 1].rstrip() + "\u2026"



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
    """One post. `file` is the cover; `files` is every frame in it, cover first.
    A group of one is a single post and behaves exactly as it always has."""

    file: str
    caption: str
    capture_date: str | None = None
    score: float | None = None
    enqueued_at: str | None = None
    near_dupe_of: str | None = None
    pin: int | None = None
    files: list[str] = field(default_factory=list)
    carousel_caption: str | None = None

    def __post_init__(self) -> None:
        if not self.files:
            self.files = [self.file]
        elif self.files[0] != self.file:
            self.files = [self.file] + [f for f in self.files if f != self.file]

    @property
    def is_carousel(self) -> bool:
        return len(self.files) > 1

    @property
    def post_caption(self) -> str:
        """A carousel posts the ringmaster paragraph if the ranker wrote one;
        without one it falls back to the cover's caption rather than posting
        nothing, and enqueue warns so the owner notices the gap."""
        if not self.is_carousel:
            return self.caption
        return one_paragraph(self.carousel_caption or self.caption)

    @classmethod
    def from_dict(cls, d: dict) -> "QueueEntry":
        return cls(
            file=d["file"],
            caption=d.get("caption", ""),
            capture_date=d.get("capture_date"),
            score=d.get("score"),
            enqueued_at=d.get("enqueued_at"),
            near_dupe_of=d.get("near_dupe_of"),
            pin=d.get("pin"),
            files=list(d.get("files") or []),
            carousel_caption=d.get("carousel_caption"),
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
        if self.pin is not None:                   # absent stays absent: see the round-trip test
            d["pin"] = self.pin
        if self.is_carousel:                       # single-post manifests stay as they were
            d["files"] = list(self.files)
            if self.carousel_caption:
                d["carousel_caption"] = self.carousel_caption
        return d
