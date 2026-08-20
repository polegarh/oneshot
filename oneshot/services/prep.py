from __future__ import annotations

import json
from pathlib import Path

from .images import ImageService, capture_time, list_jpegs


def _day_of(src: Path) -> str | None:
    ct = capture_time(src)
    return ct.date().isoformat() if ct else None


def frames_for_day(jpegs: list[Path], day: str | None) -> list[Path]:
    """day is a YYYY-MM-DD, "latest" for the most recent day present, or None for all."""
    if not day:
        return jpegs
    if day == "latest":
        days = [d for d in (_day_of(p) for p in jpegs) if d]
        if not days:
            return jpegs
        day = max(days)
    return [p for p in jpegs if _day_of(p) == day]


def prep(folder: Path, images: ImageService | None = None, day: str | None = None) -> dict:
    """Downscale a day's JPEGs into <folder>/.thumbs/ for stage-1 ranking."""
    folder = Path(folder)
    if not folder.is_dir():
        raise SystemExit(f"not a folder: {folder}")
    images = images or ImageService()

    jpegs = list_jpegs(folder)
    if not jpegs:
        raise SystemExit(f"no JPEGs in {folder}")

    scoped = frames_for_day(jpegs, day)
    if not scoped:
        raise SystemExit(f"no JPEGs in {folder} for day {day!r}")

    thumbs_dir = folder / ".thumbs"
    thumbs_dir.mkdir(exist_ok=True)

    entries = []
    for src in scoped:
        (thumbs_dir / src.name).write_bytes(images.thumbnail(src))
        ct = capture_time(src)
        entries.append({
            "file": src.name,
            "thumb": str(thumbs_dir / src.name),
            "capture_time": ct.isoformat() if ct else None,
        })

    manifest = {"folder": str(folder), "day": day, "count": len(entries), "frames": entries}
    (thumbs_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest
