from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from ..models import QueueEntry
from .images import capture_time


def _dupe_target(entry: dict) -> str | None:
    if entry.get("near_dupe_of"):
        return entry["near_dupe_of"]
    for f in entry.get("flags") or []:
        if isinstance(f, str) and f.startswith("near_dupe_of:"):
            return f.split(":", 1)[1].strip()
    return None


def _capture_day(src: Path) -> str:
    """EXIF first. Edited exports often have it stripped, and dating those to
    today would sort them behind frames shot after them, so fall back to the
    file's own mtime."""
    ct = capture_time(src)
    if ct:
        return ct.date().isoformat()
    try:
        return datetime.fromtimestamp(src.stat().st_mtime).date().isoformat()
    except OSError:
        return datetime.now().date().isoformat()


class Queue:
    def __init__(self, folder: Path):
        self.folder = Path(folder)

    @property
    def dir(self) -> Path:
        return self.folder / "queue"

    @property
    def posted_dir(self) -> Path:
        return self.folder / "posted"

    @property
    def _manifest(self) -> Path:
        return self.dir / "queue.json"

    def load(self) -> list[QueueEntry]:
        if not self._manifest.exists():
            return []
        return [QueueEntry.from_dict(d) for d in json.loads(self._manifest.read_text())]

    def _write(self, entries: list[QueueEntry]) -> None:
        self._manifest.write_text(json.dumps([e.to_dict() for e in entries], indent=2))

    def enqueue(self, items, *, already_posted=frozenset(),
                now: datetime | None = None) -> list[QueueEntry]:
        """Copy approved frames into queue/ with their captions. Skips anything
        already queued or posted, and near-dupes whose keeper is already
        represented (highest score wins the cluster)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        now = now or datetime.now(timezone.utc)

        entries = self.load()
        represented = {e.file for e in entries} | set(already_posted)
        added: list[QueueEntry] = []
        for item in sorted(items, key=lambda i: -(i.get("score") or 0)):
            fname = item["file"]
            target = _dupe_target(item)
            if fname in represented or (target and target in represented):
                continue
            src = self.folder / fname
            if not src.exists():
                raise SystemExit(f"cannot queue missing file: {src}")
            shutil.copy2(src, self.dir / fname)
            entry = QueueEntry(
                file=fname,
                caption=item["caption"],
                capture_date=_capture_day(src),
                score=item.get("score"),
                enqueued_at=now.isoformat(),
                near_dupe_of=target,
            )
            entries.append(entry)
            represented.add(fname)
            added.append(entry)

        self._write(entries)
        return added

    def next_unposted(self, posted_files: set[str]) -> QueueEntry | None:
        """Oldest-by-capture queued frame not yet posted. posted_files is a safety
        net; posting already moves frames out of the queue via mark_posted."""
        pending = [e for e in self.load() if e.file not in posted_files]
        if not pending:
            return None
        return min(pending, key=lambda e: (e.capture_date or "", e.file))

    def mark_posted(self, file: str) -> None:
        """Drop a posted frame from the manifest and move it queue/ -> posted/, so a
        lost posted-log can't cause a re-post."""
        self._write([e for e in self.load() if e.file != file])
        src = self.dir / file
        if src.exists():
            self.posted_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(self.posted_dir / file))


class PostedLog:
    def __init__(self, folder: Path):
        self.path = Path(folder) / ".posted.json"

    def load(self) -> list[dict]:
        """Append-only log. Tolerates the legacy single-dict format by wrapping it."""
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text())
        return data if isinstance(data, list) else [data]

    def append(self, record: dict) -> None:
        log = self.load()
        log.append(record)
        self.path.write_text(json.dumps(log, indent=2))

    def winners(self) -> set[str]:
        return {r.get("winner") for r in self.load()}

    def posted_for_day(self, day: str) -> dict | None:
        return next((r for r in self.load() if r.get("day") == day), None)

    def last_posted_at(self) -> datetime | None:
        """Timestamp of the most recent post, whatever day it landed on."""
        stamps = []
        for r in self.load():
            ts = r.get("posted_at")
            if not ts:
                continue
            try:
                parsed = datetime.fromisoformat(ts)
            except ValueError:
                continue
            stamps.append(parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc))
        return max(stamps) if stamps else None

    def posted_on(self, day) -> dict | None:
        """The record actually published on local calendar date `day` (by posted_at)."""
        for r in self.load():
            ts = r.get("posted_at")
            if not ts:
                continue
            try:
                if datetime.fromisoformat(ts).astimezone().date() == day:
                    return r
            except ValueError:
                continue
        return None
