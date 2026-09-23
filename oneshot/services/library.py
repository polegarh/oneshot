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
        self.overflow: list[str] = []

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
        """Copy approved frames into queue/ with their captions, gathering the
        ranker's themed sets into one post each.

        Two different signals, doing two different jobs. `near_dupe_of` still means
        redundant — several frames of one moment, keep the best and drop the rest,
        exactly as before. `set` is the new one: the ranker names a theme and lists
        the frames that belong to it, and those become a carousel. They are
        deliberately not the same thing. Frames of one moment make a repetitive
        carousel; frames that share an idea but not a subject make a good one, and
        only something that can look at the pictures can tell them apart."""
        self.dir.mkdir(parents=True, exist_ok=True)
        now = now or datetime.now(timezone.utc)

        entries = self.load()
        represented = {f for e in entries for f in e.files} | set(already_posted)
        added: list[QueueEntry] = []
        self.overflow = []          # frames a set's 10-item cap cut, so enqueue can say so
        for members in self._sets(items, represented, set(already_posted)):
            if len(members) > MAX_CAROUSEL_ITEMS:      # Instagram publishes at most 10
                self.overflow += [i["file"] for i in members[MAX_CAROUSEL_ITEMS:]]
                members = members[:MAX_CAROUSEL_ITEMS]
            cover = members[0]
            for item in members:
                if not (self.folder / item["file"]).exists():
                    raise SystemExit(f"cannot queue missing file: {self.folder / item['file']}")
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
    def _dupe_root(fname: str, link: dict[str, str]) -> str:
        """Follow near_dupe_of links to the end of the chain.

        Walking these links in score order used to decide the answer: the same
        three frames could come out as one post or as two posts of near-duplicates
        depending on which way the scores ran. Resolving to a root makes link
        direction and score order irrelevant. Real batches contain cycles — two
        frames each flagged as the dupe of the other — so a seen-set ends the walk
        and the cycle's lowest filename is its root, which is arbitrary but stable."""
        seen = [fname]
        cur = fname
        while cur in link:
            nxt = link[cur]
            if nxt in seen:
                return min(seen[seen.index(nxt):])
            seen.append(nxt)
            cur = nxt
        return cur

    @classmethod
    def _sets(cls, items, represented: set[str], already_posted: set[str]) -> list[list[dict]]:
        """Drop redundant frames, then group what survives by the ranker's `set`.

        Order inside a set is the order the ranker listed them in, because only the
        ranker knows whether it wrote a sequence that has to read in time or a theme
        that should lead with its strongest frame. The first frame is the cover."""
        link = {i["file"]: t for i in items if (t := _dupe_target(i))}
        by_root: dict[str, list[dict]] = {}
        for item in items:
            by_root.setdefault(cls._dupe_root(item["file"], link), []).append(item)

        kept = []
        for root, members in by_root.items():
            names = {m["file"] for m in members} | {root}
            if names & already_posted or names & represented:
                continue                      # the moment is already up or already queued
            best = max(members, key=lambda i: ((i.get("score") or 0), i["file"]))
            kept.append(best)
            represented.add(best["file"])

        order = {i["file"]: n for n, i in enumerate(items)}
        groups: dict[str, list[dict]] = {}
        singles: list[list[dict]] = []
        for item in sorted(kept, key=lambda i: order.get(i["file"], 0)):
            name = (item.get("set") or "").strip()
            if name:
                groups.setdefault(name, []).append(item)
            else:
                singles.append([item])
        return list(groups.values()) + singles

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
        return next(iter(self.posted_all_on(day)), None)

    def posted_all_on(self, day) -> list[dict]:
        """Every record published on local calendar date `day`.

        Normally one. More than one means the once-a-day gate did not hold, which
        is the case worth being able to count rather than merely detect."""
        out = []
        for r in self.load():
            ts = r.get("posted_at")
            if not ts:
                continue
            try:
                if datetime.fromisoformat(ts).astimezone().date() == day:
                    out.append(r)
            except ValueError:
                continue
        return out

    def posted_count_on(self, day) -> int:
        """How many posts this local calendar date already carries.

        An outcome_unknown record counts. It may be live, and a notification that
        called it the first post of the day when Instagram already has one would
        be wrong in the direction that matters."""
        return len(self.posted_all_on(day))
