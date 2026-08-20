from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import images

QUEUE_DIR = "queue"
QUEUE_MANIFEST = "queue.json"
POSTED_DIR = "posted"


def queue_dir(folder: Path) -> Path:
    return Path(folder) / QUEUE_DIR


def posted_dir(folder: Path) -> Path:
    return Path(folder) / POSTED_DIR


def _manifest_path(folder: Path) -> Path:
    return queue_dir(folder) / QUEUE_MANIFEST


def load_queue(folder: Path) -> list[dict]:
    p = _manifest_path(folder)
    return json.loads(p.read_text()) if p.exists() else []


def _capture_day(src: Path) -> str:
    ct = images.capture_time(src)
    return (ct.date() if ct else datetime.now().date()).isoformat()


def dupe_target(entry: dict) -> str | None:
    """The file this frame is a near-dupe of, from a `near_dupe_of` field or a
    `near_dupe_of:FILE` flag."""
    if entry.get("near_dupe_of"):
        return entry["near_dupe_of"]
    for f in entry.get("flags") or []:
        if isinstance(f, str) and f.startswith("near_dupe_of:"):
            return f.split(":", 1)[1].strip()
    return None


def enqueue(folder: Path, entries, *, already_posted=frozenset(),
            now: datetime | None = None) -> list[dict]:
    """Copy approved frames into queue/ with their captions. Returns the newly
    added records. Skips anything already queued or posted, and near-dupes whose
    keeper is already represented (highest score wins the cluster)."""
    folder = Path(folder)
    qdir = queue_dir(folder)
    qdir.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)

    manifest = load_queue(folder)
    represented = {e["file"] for e in manifest} | set(already_posted)
    added: list[dict] = []
    for e in sorted(entries, key=lambda e: -(e.get("score") or 0)):
        fname = e["file"]
        target = dupe_target(e)
        if fname in represented or (target and target in represented):
            continue
        src = folder / fname
        if not src.exists():
            raise SystemExit(f"cannot queue missing file: {src}")
        shutil.copy2(src, qdir / fname)
        rec = {
            "file": fname,
            "capture_date": _capture_day(src),
            "score": e.get("score"),
            "caption": e["caption"],
            "enqueued_at": now.isoformat(),
        }
        if target:
            rec["near_dupe_of"] = target
        manifest.append(rec)
        represented.add(fname)
        added.append(rec)

    _manifest_path(folder).write_text(json.dumps(manifest, indent=2))
    return added


def next_unposted(folder: Path, posted_files: set[str]) -> dict | None:
    """Oldest-by-capture queued frame not yet posted. posted_files is a safety net;
    posting already moves frames out of the queue via mark_posted."""
    pending = [e for e in load_queue(folder) if e["file"] not in posted_files]
    if not pending:
        return None
    return min(pending, key=lambda e: (e.get("capture_date") or "", e["file"]))


def mark_posted(folder: Path, file: str) -> None:
    """Drop a posted frame from the manifest and move it queue/ -> posted/, so a
    lost posted-log can't cause a re-post."""
    folder = Path(folder)
    remaining = [e for e in load_queue(folder) if e["file"] != file]
    _manifest_path(folder).write_text(json.dumps(remaining, indent=2))

    src = queue_dir(folder) / file
    if src.exists():
        dest = posted_dir(folder)
        dest.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest / file))
