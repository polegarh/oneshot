"""Read and validate the verdict.json that Claude Code writes after ranking.

Kept separate so both the CLI and tests share one parser. Defensive about
markdown fences even though Claude Code writes the file directly.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

_FENCE = re.compile(r"^```[a-zA-Z]*\n|\n```$")


@dataclass
class Verdict:
    winner: str
    caption: str
    reasoning: str
    ranked: list[dict]
    raw: dict


def parse_verdict(text: str) -> Verdict:
    """Parse verdict text -> Verdict. Strips ``` fences, validates required keys."""
    cleaned = text.strip()
    cleaned = _FENCE.sub("", cleaned).strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise ValueError(f"verdict is not valid JSON: {e}") from e

    for key in ("winner", "caption"):
        if not data.get(key):
            raise ValueError(f"verdict missing required field: {key!r}")

    return Verdict(
        winner=str(data["winner"]).strip(),
        caption=str(data["caption"]).strip(),
        reasoning=str(data.get("reasoning", "")).strip(),
        ranked=list(data.get("ranked", [])),
        raw=data,
    )


def load_verdict(path: Path) -> Verdict:
    return parse_verdict(Path(path).read_text())
