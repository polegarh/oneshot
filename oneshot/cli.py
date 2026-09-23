from __future__ import annotations

import argparse
import signal
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import load_env, photos_dir
from .models import IGConfig, Verdict
from .services import (
    ImageService, InstagramPublisher, PostedLog, Queue, TokenStore, build_session,
    capture_time, prep,
)

DEFAULT_FOLDER = photos_dir()
QUEUE_SCORE_MIN = 8.0
DRIP_TIMEOUT_SECONDS = 600
MIN_HOURS_BETWEEN_POSTS = 12
RETRY_OFFSETS = ((0, 0), (0, 20), (0, 40), (1, 0), (2, 0))


def winner_day(folder: Path, winner: str) -> str:
    ct = capture_time(Path(folder) / winner)
    return (ct.date() if ct else datetime.now().date()).isoformat()


def drip_gate(folder: Path, now: datetime, force: bool = False) -> tuple[bool, str]:
    """At most one post per calendar day, and never two inside
    MIN_HOURS_BETWEEN_POSTS. No time-of-day gate: a laptop asleep at the
    scheduled hour runs the missed job on wake, and that catch-up should post,
    not skip. The spacing rule is what keeps a late-night catch-up and the next
    morning's wake-up from landing back to back — a calendar day alone reads
    those as two different days."""
    if force:
        return True, ""
    log = PostedLog(folder)
    rec = log.posted_on(now.date())
    if rec:
        return False, f"already posted today ({rec.get('winner')})"
    last = log.last_posted_at()
    if last:
        gap = now - last
        if gap < timedelta(hours=MIN_HOURS_BETWEEN_POSTS):
            hours = gap.total_seconds() / 3600
            return False, (f"last post was {hours:.1f}h ago "
                           f"(minimum {MIN_HOURS_BETWEEN_POSTS}h apart)")
    return True, ""


@contextmanager
def watchdog(seconds: int = DRIP_TIMEOUT_SECONDS):
    """Bound the whole run. launchd refuses to start the next firing while this
    one is alive, so an unbounded hang costs every following night, not just
    tonight."""
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def _expire(signum, frame):
        raise TimeoutError(f"post-next exceeded {seconds}s — aborting so the next run can start")

    previous = signal.signal(signal.SIGALRM, _expire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def notify(title: str, message: str) -> None:
    """Surface drip failures on the desktop; silence read as success for 8 days."""
    if sys.platform != "darwin":
        return
    text = message.replace('"', "'")[:200]
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{text}" with title "{title}"'],
            check=False, capture_output=True, timeout=10)
    except Exception:
        pass


def schedule_entries(hour: int) -> list[tuple[int, int]]:
    """The scheduled slot plus retries, clamped to the same calendar day: the
    once-per-day gate is what makes a retry a no-op, so a slot that crossed
    midnight would read as a fresh day and post twice."""
    return [(hour + dh, dm) for dh, dm in RETRY_OFFSETS if hour + dh <= 23]


def render_schedule(hour: int) -> str:
    rows = []
    for h, m in schedule_entries(hour):
        rows.append("        <dict>\n"
                    f"            <key>Hour</key><integer>{h}</integer>\n"
                    f"            <key>Minute</key><integer>{m}</integer>\n"
                    "        </dict>")
    return "\n".join(rows)


def _publish(images: ImageService, winner_path: Path, caption: str, env_path: str) -> dict:
    http = build_session()
    env = load_env(env_path)
    cfg = IGConfig.from_env(env)
    store = TokenStore()
    tok = store.refresh_if_stale(store.load(cfg.access_token), http)
    cfg = IGConfig(cfg.user_id, tok.access_token)

    image = images.for_instagram(winner_path)
    print(f"Staged {winner_path.name} ({len(image) // 1024} KB). Publishing…")
    return InstagramPublisher(cfg, http, imgbb_key=env.get("IMGBB_API_KEY")).publish(image, caption)


def cmd_prep(args) -> int:
    folder = Path(args.folder).expanduser()
    manifest = prep(folder, ImageService(), day=args.day)
    thumbs = folder / ".thumbs"
    scope = f" from {args.day}" if args.day else ""
    print(f"Prepped {manifest['count']} frame(s){scope} -> {thumbs}")
    print("\nNext: ask Claude Code to rank them, e.g.\n")
    print(f'  "Follow RUBRIC.md and rank the thumbnails in {thumbs},')
    print(f'   then write the verdict to {folder / "verdict.json"}"\n')
    return 0


def cmd_detail(args) -> int:
    folder = Path(args.folder).expanduser()
    images = ImageService()
    out = folder / ".detail"
    out.mkdir(exist_ok=True)
    for name in args.files:
        src = folder / name
        if not src.exists():
            raise SystemExit(f"file not found: {src}")
        views = images.detail(src)
        (out / name).write_bytes(views["full"])
        (out / f"{Path(name).stem}.crop.jpg").write_bytes(views["crop"])
    print(f"Wrote {len(args.files)} finalist(s) x2 views -> {out}")
    print("\nStage 2: inspect each finalist's full frame AND its native-res .crop.jpg")
    print("(that's where soft focus shows). Then write the winner to verdict.json.")
    return 0


def _confirm(v: Verdict, winner_path: Path) -> bool:
    print("\n" + "=" * 60)
    print(f"WINNER:   {winner_path.name}")
    print(f"CAPTION:  {v.caption}")
    if v.reasoning:
        print(f"WHY:      {v.reasoning}")
    print("=" * 60)
    if sys.platform == "darwin":
        subprocess.run(["open", str(winner_path)], check=False)
    return input("\nPost this to Instagram? [y/N] ").strip().lower() in ("y", "yes")


def cmd_post(args) -> int:
    folder = Path(args.folder).expanduser()
    verdict_path = Path(args.verdict).expanduser() if args.verdict else folder / "verdict.json"
    if not verdict_path.exists():
        raise SystemExit(f"no verdict at {verdict_path} — run prep + have Claude Code rank first")

    v = Verdict.load(verdict_path)
    winner_path = folder / v.winner
    if not winner_path.exists():
        raise SystemExit(f"winner file not found: {winner_path}")

    day = winner_day(folder, v.winner)
    log = PostedLog(folder)
    prior = log.posted_for_day(day)
    if prior and not args.force:
        raise SystemExit(
            f"already posted the {day} photo ({prior.get('winner')}, media "
            f"{prior.get('media_id')}). Use --force to re-post that day."
        )

    if not args.yes and not _confirm(v, winner_path):
        print("Skipped. No post is better than a bad post.")
        return 0

    record = _publish(ImageService(), winner_path, v.caption, args.env)
    record.update({
        "day": day,
        "winner": v.winner,
        "caption": v.caption,
        "posted_at": datetime.now(timezone.utc).isoformat(),
    })
    log.append(record)
    print(f"Posted {day}. media_id={record['media_id']} (via {record.get('host', '?')})")
    if record.get("permalink"):
        print(record["permalink"])
    return 0


def cmd_enqueue(args) -> int:
    folder = Path(args.folder).expanduser()
    verdict_path = Path(args.verdict).expanduser() if args.verdict else folder / "verdict.json"
    if not verdict_path.exists():
        raise SystemExit(f"no verdict at {verdict_path} — rank + write a 'queue' list first")

    items = Verdict.load(verdict_path).queue
    eligible = [e for e in items if (e.get("score") or 0) >= QUEUE_SCORE_MIN and e.get("caption")]
    below = [e for e in items if (e.get("score") or 0) < QUEUE_SCORE_MIN]
    missing_cap = [e for e in items if (e.get("score") or 0) >= QUEUE_SCORE_MIN and not e.get("caption")]

    if not eligible:
        print(f"Nothing clears the bar (score >= {QUEUE_SCORE_MIN}) with a caption.")
        if missing_cap:
            print(f"  {len(missing_cap)} at/above the bar are MISSING a caption — add one.")
        return 0

    queue = Queue(folder)
    added = queue.enqueue(eligible, already_posted=PostedLog(folder).winners())
    print(f"Queued {len(added)} photo(s) into {queue.dir}:")
    for e in added:
        dupe = "  (kept over near-dupes)" if e.near_dupe_of else ""
        print(f"  {e.file}  [{e.score}]  shot {e.capture_date}  — {e.caption}{dupe}")
    skipped = len(eligible) - len(added)
    if skipped:
        print(f"  ({skipped} skipped: already queued/posted or a near-dupe of a queued frame)")
    if below:
        print(f"  ({len(below)} below {QUEUE_SCORE_MIN}, not queued)")
    return 0


def cmd_post_next(args) -> int:
    folder = Path(args.folder).expanduser()

    ok, reason = drip_gate(folder, datetime.now().astimezone(), force=args.force)
    if not ok:
        print(f"Skipping: {reason}.")
        return 0

    queue = Queue(folder)
    entry = queue.next_unposted(PostedLog(folder).winners())
    if not entry:
        print("Queue empty — nothing to post today. Skipping.")
        return 0

    winner_path = queue.dir / entry.file
    if not winner_path.exists():
        raise SystemExit(f"queued file missing from queue/: {winner_path}")

    try:
        with watchdog(DRIP_TIMEOUT_SECONDS):
            record = _publish(ImageService(), winner_path, entry.caption, args.env)
    except Exception as exc:
        print(f"Drip FAILED for {entry.file}: {exc}", flush=True)
        notify("oneshot drip failed", f"{entry.file}: {exc}")
        return 1

    record.update({
        "day": entry.capture_date,
        "winner": entry.file,
        "caption": entry.caption,
        "posted_at": datetime.now(timezone.utc).isoformat(),
        "source": "drip",
    })
    PostedLog(folder).append(record)
    queue.mark_posted(entry.file)
    print(f"Posted {entry.file}. media_id={record['media_id']} (via {record.get('host', '?')})")
    if record.get("permalink"):
        print(record["permalink"])
    return 0


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def cmd_init(args) -> int:
    import shutil
    repo = _repo_root()
    folder = Path(args.folder).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    print(f"Inbox folder: {folder}")

    seeded = []
    for template, target in [(".env.example", ".env"), ("RUBRIC.template.md", "RUBRIC.md")]:
        src, dst = repo / template, repo / target
        if dst.exists():
            print(f"{target} already exists — leaving it be.")
        elif src.exists():
            shutil.copy(src, dst)
            seeded.append(target)
            print(f"Created {target} from {template}.")

    print("\nNext:")
    print(f"  1. Put your Instagram creds in {repo / '.env'} (see README: Instagram auth).")
    if "RUBRIC.md" in seeded:
        print("  2. Make RUBRIC.md your own — it's YOUR taste and caption voice.")
    print(f"  3. Drop a day's photos in {folder}, then: oneshot prep --day latest")
    print("  4. Rank them (Claude Code follows RUBRIC.md), then: oneshot enqueue")
    print("  5. Automate the daily post: oneshot setup-scheduler")
    return 0


def cmd_setup_scheduler(args) -> int:
    if sys.platform != "darwin":
        raise SystemExit("setup-scheduler is macOS-only (launchd). "
                         "On Linux, run `oneshot post-next` from cron instead.")
    repo = _repo_root()
    template = repo / "scripts" / "com.oneshot.drip.template.plist"
    if not template.exists():
        raise SystemExit(f"missing template: {template}")

    if not 0 <= args.hour <= 23:
        raise SystemExit(f"--hour must be 0-23, got {args.hour}")

    photos = str(Path(args.folder).expanduser())
    text = (template.read_text()
            .replace("__PYTHON__", sys.executable)
            .replace("__REPO__", str(repo))
            .replace("__PHOTOS_DIR__", photos)
            .replace("__SCHEDULE__", render_schedule(args.hour))
            .replace("__HOUR__", str(args.hour)))

    dest = Path.home() / "Library" / "LaunchAgents" / "com.oneshot.drip.plist"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text)
    print(f"Wrote {dest}")

    subprocess.run(["launchctl", "unload", str(dest)], check=False, capture_output=True)
    r = subprocess.run(["launchctl", "load", "-w", str(dest)], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"launchctl load failed: {r.stderr.strip()}")
    slots = ", ".join(f"{h:02d}:{m:02d}" for h, m in schedule_entries(args.hour))
    print(f"Installed. Posts one queued photo daily at {args.hour}:00 (or next wake). "
          f"Retry slots: {slots}. Log: {photos}/.drip.log")
    print(f"Turn it off with: launchctl unload {dest}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oneshot")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def folder_arg(p, help):
        p.add_argument("folder", nargs="?", default=DEFAULT_FOLDER,
                       help=f"{help} (default: {DEFAULT_FOLDER})")

    p = sub.add_parser("init", help="bootstrap a new account (inbox folder + .env + RUBRIC.md)")
    folder_arg(p, "inbox folder to create")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("setup-scheduler", help="install the daily-post scheduler (macOS launchd)")
    folder_arg(p, "inbox folder the drip reads")
    p.add_argument("--hour", type=int, default=21, help="hour of day to post, 0-23 (default: 21)")
    p.set_defaults(func=cmd_setup_scheduler)

    p = sub.add_parser("prep", help="downscale a day's JPEGs into thumbnails for ranking")
    folder_arg(p, "folder of JPEGs")
    p.add_argument("--day", help="only frames shot on this capture day: YYYY-MM-DD, "
                                 "or 'latest' for the most recent day in the folder")
    p.set_defaults(func=cmd_prep)

    p = sub.add_parser("detail", help="stage-2 sharpness gate: high-detail views of finalists")
    p.add_argument("folder")
    p.add_argument("files", nargs="+", help="finalist JPEG filenames to inspect")
    p.set_defaults(func=cmd_detail)

    p = sub.add_parser("post", help="publish the approved winner to Instagram")
    folder_arg(p, "folder of JPEGs")
    p.add_argument("--verdict", help="path to verdict.json (default: <folder>/verdict.json)")
    p.add_argument("--env", default=".env", help="env file with IG creds")
    p.add_argument("--yes", action="store_true", help="skip the approval prompt")
    p.add_argument("--force", action="store_true", help="post even if already posted")
    p.set_defaults(func=cmd_post)

    p = sub.add_parser("enqueue", help="curation: add this batch's 8+ frames (with captions) to the drip queue")
    folder_arg(p, "folder of JPEGs")
    p.add_argument("--verdict", help="path to verdict.json with a 'queue' list (default: <folder>/verdict.json)")
    p.set_defaults(func=cmd_enqueue)

    p = sub.add_parser("post-next", help="drip: post the oldest unposted queued photo (run by the scheduler)")
    folder_arg(p, "folder of JPEGs")
    p.add_argument("--env", default=".env", help="env file with IG creds")
    p.add_argument("--force", action="store_true", help="bypass the once-per-day guard (manual runs)")
    p.set_defaults(func=cmd_post_next)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
