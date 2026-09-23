from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from ..models import MAX_CAROUSEL_ITEMS, QueueEntry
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
        """Copy approved frames into queue/ with their captions, grouping related
        frames into one post.

        Related means near_dupe_of — the similarity signal the ranker already
        emits. Reusing it is deliberate: a second, separate notion of "related"
        could disagree with the first, and then the queue and the ranker would be
        describing different pictures. What changed is what we do with a cluster:
        it used to be thinned down to its best frame, and now it is carried whole
        and published as a carousel. A cluster of one is a single post, byte for
        byte as before."""
        self.dir.mkdir(parents=True, exist_ok=True)
        now = now or datetime.now(timezone.utc)

        entries = self.load()
        represented = {f for e in entries for f in e.files} | set(already_posted)
        added: list[QueueEntry] = []
        for members in self._clusters(items, represented, set(already_posted)):
            members = sorted(members, key=lambda i: (-(i.get("score") or 0), i["file"]))
            members = members[:MAX_CAROUSEL_ITEMS]     # Instagram publishes at most 10
            cover = members[0]
            for item in members:
                src = self.folder / item["file"]
                if not src.exists():
                    raise SystemExit(f"cannot queue missing file: {src}")
            for item in members:
                shutil.copy2(self.folder / item["file"], self.dir / item["file"])
            entry = QueueEntry(
                file=cover["file"],
                caption=cover["caption"],
                capture_date=_capture_day(self.folder / cover["file"]),
                score=cover.get("score"),
                enqueued_at=now.isoformat(),
                near_dupe_of=_dupe_target(cover),
                files=[i["file"] for i in members],
                carousel_caption=next(
                    (i["carousel_caption"] for i in members if i.get("carousel_caption")), None),
            )
            entries.append(entry)
            represented.update(entry.files)
            added.append(entry)

        self._write(entries)
        return added

    @staticmethod
    def _clusters(items, represented: set[str], already_posted: set[str]) -> list[list[dict]]:
        """Walk near_dupe_of links into clusters, highest score first so the best
        frame of a cluster is the one the rest attach to."""
        ordered = sorted(items, key=lambda i: (-(i.get("score") or 0), i["file"]))
        present = {i["file"] for i in ordered}
        groups: dict[str, list[dict]] = {}
        head_of: dict[str, str] = {}
        for item in ordered:
            fname = item["file"]
            if fname in represented:
                continue
            target = _dupe_target(item)
            if target and (target in already_posted or target in represented):
                continue          # the keeper is already up or already queued
            head = None
            if target:
                head = head_of.get(target) or (target if target in present else None)
            if head is None:
                head = fname
            groups.setdefault(head, []).append(item)
            head_of[fname] = head
        return list(groups.values())

    def next_unposted(self, posted_files: set[str]) -> QueueEntry | None:
        """Oldest-by-capture queued post not yet published. posted_files is a safety
        net; posting already moves frames out of the queue via mark_posted. A post
        counts as done if any of its frames has been published, so a half-recorded
        carousel is never partly reposted."""
        pending = [e for e in self.load() if not (set(e.files) & posted_files)]
        if not pending:
            return None
        return min(pending, key=lambda e: (e.capture_date or "", e.file))

    def mark_posted(self, posted: "QueueEntry | str") -> None:
        """Drop a posted entry from the manifest and move every frame in it
        queue/ -> posted/, so a lost posted-log can't cause a re-post."""
        cover = posted if isinstance(posted, str) else posted.file
        files = [cover] if isinstance(posted, str) else list(posted.files)
        self._write([e for e in self.load() if e.file != cover])
        self.posted_dir.mkdir(parents=True, exist_ok=True)
        for name in files:
            src = self.dir / name
            if src.exists():
                shutil.move(str(src), str(self.posted_dir / name))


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
        """Every frame ever published, not just each post's cover — otherwise a
        frame that rode along in a carousel could be queued again on its own."""
        names: set[str] = set()
        for r in self.load():
            names.add(r.get("winner"))
            names.update(r.get("files") or [])
        return names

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
