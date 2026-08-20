"""The post queue — the backbone of the drip pipeline.

Two deliberately decoupled phases (see RUBRIC.md for the rating bar):

- **Curation** (`enqueue`): creative, human/Claude-in-the-loop, run on the day you
  dump photos. Every frame is rated; the ones clearing the bar (score >= 8) are
  copied into `queue/` WITH a pre-written caption each. Approval happens here.
- **Drip** (`next_unposted`): deterministic, run by the 9pm scheduler. Picks the
  oldest-by-capture frame not yet posted. No judgment, no LLM, no API key — the
  caption was already written at curation time and rides along in the manifest.

The queue is a folder of full-res JPEGs plus `queue.json`, so clearing the raw
inbox never loses a queued photo.
"""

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
    """The file this frame is a near-duplicate of, if flagged. Supports an
    explicit `near_dupe_of` field or a `near_dupe_of:FILE` entry in `flags`."""
    t = entry.get("near_dupe_of")
    if t:
        return t
    for f in entry.get("flags") or []:
        if isinstance(f, str) and f.startswith("near_dupe_of:"):
            return f.split(":", 1)[1].strip()
    return None


def enqueue(folder: Path, entries, *, already_posted=frozenset(),
            now: datetime | None = None) -> list[dict]:
    """Copy each approved frame into queue/ and record it in the manifest.

    `entries` is an iterable of dicts with at least {file, caption}; `score` and
    an optional near-dupe flag are honored. Returns only the newly added records.

    Skips, so the drip never posts the same moment twice:
    - files already in the queue (idempotent re-runs);
    - files already posted (`already_posted`);
    - **near-duplicates** whose better sibling is already represented — entries
      are considered high-score-first, so the keeper of a burst wins and the rest
      are suppressed (this is what stops "group smiling" AND "group not smiling"
      both going out on consecutive days).
    """
    folder = Path(folder)
    qdir = queue_dir(folder)
    qdir.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)

    manifest = load_queue(folder)
    represented = {e["file"] for e in manifest} | set(already_posted)
    added: list[dict] = []
    # highest score first: the cluster's keeper is seen before its near-dupes
    for e in sorted(entries, key=lambda e: -(e.get("score") or 0)):
        fname = e["file"]
        if fname in represented:
            continue
        target = dupe_target(e)
        if target and target in represented:
            continue  # its sharper/better sibling is already queued or posted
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
    """The oldest-by-capture queued entry whose file has not been posted yet.

    The queue holds only pending frames (posting moves them out via
    `mark_posted`), but `posted_files` from the log is still applied as a safety
    net. Oldest-first drains the backlog chronologically so nothing is stranded.
    """
    pending = [e for e in load_queue(folder) if e["file"] not in posted_files]
    if not pending:
        return None
    return min(pending, key=lambda e: (e.get("capture_date") or "", e["file"]))


def mark_posted(folder: Path, file: str) -> None:
    """Retire a frame after it posts: drop it from the manifest and move the file
    from `queue/` into `posted/`.

    This is what keeps the queue meaning "genuinely pending" — so even if the
    posted log is ever lost, the drip can't re-post something already gone out.
    """
    folder = Path(folder)
    remaining = [e for e in load_queue(folder) if e["file"] != file]
    _manifest_path(folder).write_text(json.dumps(remaining, indent=2))

    src = queue_dir(folder) / file
    if src.exists():
        dest = posted_dir(folder)
        dest.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest / file))
