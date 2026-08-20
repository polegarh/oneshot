"""`oneshot prep <folder>` — downscale a day's JPEGs into thumbnails.

Claude Code then reads the thumbnails (cheap on context) to rank them.
Writes <folder>/.thumbs/*.jpg and <folder>/.thumbs/manifest.json.

The folder is a rolling inbox holding many days of frames, so `prep` can scope
to a single capture day (`day=` a YYYY-MM-DD, or "latest") — otherwise you'd rank
weeks of photos at once.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import images


def _day_of(src: Path) -> str | None:
    ct = images.capture_time(src)
    return ct.date().isoformat() if ct else None


def frames_for_day(jpegs: list[Path], day: str | None) -> list[Path]:
    """Filter frames to a capture day. `day` is a YYYY-MM-DD, or "latest" for the
    most recent day present, or None to keep everything."""
    if not day:
        return jpegs
    if day == "latest":
        days = [d for d in (_day_of(p) for p in jpegs) if d]
        if not days:
            return jpegs
        day = max(days)
    return [p for p in jpegs if _day_of(p) == day]


def prep(folder: Path, day: str | None = None) -> dict:
    """Downscale JPEGs in `folder` (optionally only one capture `day`); manifest."""
    folder = Path(folder)
    if not folder.is_dir():
        raise SystemExit(f"not a folder: {folder}")

    jpegs = images.list_jpegs(folder)
    if not jpegs:
        raise SystemExit(f"no JPEGs in {folder}")

    scoped = frames_for_day(jpegs, day)
    if not scoped:
        raise SystemExit(f"no JPEGs in {folder} for day {day!r}")

    thumbs_dir = folder / ".thumbs"
    thumbs_dir.mkdir(exist_ok=True)

    entries = []
    for src in scoped:
        data = images.downscale(src)
        thumb = thumbs_dir / src.name
        thumb.write_bytes(data)
        ct = images.capture_time(src)
        entries.append({
            "file": src.name,
            "thumb": str(thumb),
            "capture_time": ct.isoformat() if ct else None,
        })

    manifest = {"folder": str(folder), "day": day, "count": len(entries), "frames": entries}
    (thumbs_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest
