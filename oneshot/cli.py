"""oneshot CLI: `prep` a folder for Claude Code, then `post` the approved winner.

Ranking is not a subcommand — Claude Code does it (see RUBRIC.md). This CLI is
the deterministic bookends around that.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import images, publish
from .config import IGConfig, load_env, photos_dir
from .verdict import load_verdict

POSTED_LOG = ".posted.json"
DEFAULT_FOLDER = photos_dir()   # per-account; override with ONESHOT_PHOTOS_DIR

# The rating bar for the queue. A frame must clear this (see RUBRIC.md) to be
# eligible for the nightly drip — "only excellent photos post."
QUEUE_SCORE_MIN = 8.0



def _posted_path(folder: Path) -> Path:
    return folder / POSTED_LOG


def load_posted(folder: Path) -> list[dict]:
    """The append-only post log for a folder, newest-last.

    The folder is a rolling inbox — new frames land in it every day and one photo
    ships per day — so the log is a LIST keyed by `day`, not a single record.
    Tolerates the legacy single-dict format (one post) by wrapping it.
    """
    p = _posted_path(folder)
    if not p.exists():
        return []
    data = json.loads(p.read_text())
    return data if isinstance(data, list) else [data]


def posted_for_day(folder: Path, day: str) -> dict | None:
    """The post record for capture-day `day` (YYYY-MM-DD), if that day shipped."""
    for rec in load_posted(folder):
        if rec.get("day") == day:
            return rec
    return None


def append_posted(folder: Path, record: dict) -> None:
    log = load_posted(folder)
    log.append(record)
    _posted_path(folder).write_text(json.dumps(log, indent=2))


def winner_day(folder: Path, winner: str) -> str:
    """The capture day (YYYY-MM-DD) of the winning frame, from EXIF.

    This is the post's identity: which day's take it represents. Falls back to
    today only when the frame carries no EXIF timestamp.
    """
    ct = images.capture_time(folder / winner)
    day = ct.date() if ct else datetime.now().date()
    return day.isoformat()


def _posted_on(record: dict, day) -> bool:
    """Was this post published on local calendar date `day`? (Uses posted_at.)"""
    ts = record.get("posted_at")
    if not ts:
        return False
    try:
        return datetime.fromisoformat(ts).astimezone().date() == day
    except ValueError:
        return False


def drip_gate(folder: Path, now: datetime, force: bool = False) -> tuple[bool, str]:
    """Whether the nightly drip may post right now. Returns (ok, reason).

    One guard: **at most one post per calendar day.** The job is SCHEDULED for
    21:00, but a MacBook is usually asleep then, so launchd runs the missed job on
    the next wake (which may be morning). We deliberately do NOT gate on time of
    day — that catch-up should post, not skip, or a laptop that sleeps at 9pm
    never posts at all. The per-day check still prevents a double when the wake-up
    catch-up and a later same-day scheduled run both fire. `force` bypasses it.
    """
    if force:
        return True, ""
    for r in load_posted(folder):
        if _posted_on(r, now.date()):
            return False, f"already posted today ({r.get('winner')})"
    return True, ""


def cmd_prep(args) -> int:
    from .prep import prep
    folder = Path(args.folder).expanduser()
    manifest = prep(folder, day=args.day)
    thumbs = folder / ".thumbs"
    scope = f" from {args.day}" if args.day else ""
    print(f"Prepped {manifest['count']} frame(s){scope} -> {thumbs}")
    print("\nNext: ask Claude Code to rank them, e.g.\n")
    print(f'  "Follow RUBRIC.md and rank the thumbnails in {thumbs},')
    print(f'   then write the verdict to {folder / "verdict.json"}"\n')
    return 0


def cmd_detail(args) -> int:
    folder = Path(args.folder).expanduser()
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
    print("\nStage 2 — inspect each finalist's full frame AND its .crop.jpg")
    print("(the crop is native-resolution: that's where you catch soft focus).")
    print("Reject any accidental blur; then write the winner to verdict.json.")
    return 0


def _confirm(v, winner_path: Path) -> bool:
    print("\n" + "=" * 60)
    print(f"WINNER:   {winner_path.name}")
    print(f"CAPTION:  {v.caption}")
    if v.reasoning:
        print(f"WHY:      {v.reasoning}")
    print("=" * 60)
    if sys.platform == "darwin":
        subprocess.run(["open", str(winner_path)], check=False)
    reply = input("\nPost this to Instagram? [y/N] ").strip().lower()
    return reply in ("y", "yes")


def cmd_post(args) -> int:
    folder = Path(args.folder).expanduser()
    verdict_path = Path(args.verdict).expanduser() if args.verdict else folder / "verdict.json"
    if not verdict_path.exists():
        raise SystemExit(f"no verdict at {verdict_path} — run prep + have Claude Code rank first")

    v = load_verdict(verdict_path)
    winner_path = folder / v.winner
    if not winner_path.exists():
        raise SystemExit(f"winner file not found: {winner_path}")

    day = winner_day(folder, v.winner)
    prior = posted_for_day(folder, day)
    if prior and not args.force:
        raise SystemExit(
            f"already posted the {day} photo ({prior.get('winner')}, media "
            f"{prior.get('media_id')}). Use --force to re-post that day."
        )

    if not args.yes and not _confirm(v, winner_path):
        print("Skipped. No post is better than a bad post.")
        return 0

    import requests
    http = requests.Session()

    env = load_env(args.env)
    cfg = IGConfig.from_env(env)
    tok = publish.load_token(cfg.access_token)
    tok = publish.refresh_if_stale(tok, http)
    cfg = IGConfig(user_id=cfg.user_id, access_token=tok.access_token)

    image = images.ig_resize(winner_path)
    print(f"Staged {winner_path.name} ({len(image) // 1024} KB). Publishing…")
    record = publish.publish_image(cfg, image, v.caption, http,
                                   imgbb_key=env.get("IMGBB_API_KEY"))

    record.update({
        "day": day,
        "winner": v.winner,
        "caption": v.caption,
        "posted_at": datetime.now(timezone.utc).isoformat(),
    })
    append_posted(folder, record)
    print(f"Posted {day}. media_id={record['media_id']} (via {record.get('host', '?')})")
    if record.get("permalink"):
        print(record["permalink"])
    return 0


def cmd_enqueue(args) -> int:
    """Curation step: move this batch's approved (score >= 8) frames, each with
    its pre-written caption, into the queue for the nightly drip."""
    from . import postqueue
    folder = Path(args.folder).expanduser()
    verdict_path = Path(args.verdict).expanduser() if args.verdict else folder / "verdict.json"
    if not verdict_path.exists():
        raise SystemExit(f"no verdict at {verdict_path} — rank + write a 'queue' list first")

    items = load_verdict(verdict_path).raw.get("queue") or []
    eligible = [e for e in items
                if (e.get("score") or 0) >= QUEUE_SCORE_MIN and e.get("caption")]
    below = [e for e in items if (e.get("score") or 0) < QUEUE_SCORE_MIN]
    missing_cap = [e for e in items if (e.get("score") or 0) >= QUEUE_SCORE_MIN and not e.get("caption")]

    if not eligible:
        print(f"Nothing clears the bar (score >= {QUEUE_SCORE_MIN}) with a caption.")
        if missing_cap:
            print(f"  {len(missing_cap)} at/above the bar are MISSING a caption — add one.")
        return 0

    posted_files = {r.get("winner") for r in load_posted(folder)}
    added = postqueue.enqueue(folder, eligible, already_posted=posted_files)
    print(f"Queued {len(added)} photo(s) into {postqueue.queue_dir(folder)}:")
    for r in added:
        dupe = f"  (kept over near-dupes)" if r.get("near_dupe_of") else ""
        print(f"  {r['file']}  [{r['score']}]  shot {r['capture_date']}  — {r['caption']}{dupe}")
    skipped = len(eligible) - len(added)
    if skipped:
        print(f"  ({skipped} skipped: already queued/posted or a near-duplicate of a queued frame)")
    if below:
        print(f"  ({len(below)} below {QUEUE_SCORE_MIN}, not queued)")
    return 0


def cmd_post_next(args) -> int:
    """Drip step (run by the 9pm scheduler): post the oldest unposted queued
    photo. Empty queue -> skip quietly. Fully deterministic, no ranking."""
    from . import postqueue
    folder = Path(args.folder).expanduser()

    ok, reason = drip_gate(folder, datetime.now().astimezone(), force=args.force)
    if not ok:
        print(f"Skipping: {reason}.")
        return 0

    posted_files = {r.get("winner") for r in load_posted(folder)}
    entry = postqueue.next_unposted(folder, posted_files)
    if not entry:
        print("Queue empty — nothing to post today. Skipping.")
        return 0

    winner_path = postqueue.queue_dir(folder) / entry["file"]
    if not winner_path.exists():
        raise SystemExit(f"queued file missing from queue/: {winner_path}")

    import requests
    http = requests.Session()

    env = load_env(args.env)
    cfg = IGConfig.from_env(env)
    tok = publish.load_token(cfg.access_token)
    tok = publish.refresh_if_stale(tok, http)
    cfg = IGConfig(user_id=cfg.user_id, access_token=tok.access_token)

    image = images.ig_resize(winner_path)
    print(f"Staged {entry['file']} ({len(image) // 1024} KB). Publishing…")
    record = publish.publish_image(cfg, image, entry["caption"], http,
                                   imgbb_key=env.get("IMGBB_API_KEY"))
    record.update({
        "day": entry.get("capture_date"),
        "winner": entry["file"],
        "caption": entry["caption"],
        "posted_at": datetime.now(timezone.utc).isoformat(),
        "source": "drip",
    })
    append_posted(folder, record)
    postqueue.mark_posted(folder, entry["file"])   # queue/ -> posted/, drop from manifest
    print(f"Posted {entry['file']}. media_id={record['media_id']} (via {record.get('host', '?')})")
    if record.get("permalink"):
        print(record["permalink"])
    return 0


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def cmd_init(args) -> int:
    """Bootstrap a new account: make the inbox folder and seed .env + RUBRIC.md
    from the shipped templates, then print the next steps."""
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
    """Render the LaunchAgent from the template with THIS machine's paths and
    install it, so the drip runs daily without any hand-edited plist."""
    if sys.platform != "darwin":
        raise SystemExit("setup-scheduler is macOS-only (uses launchd). "
                         "On Linux, run `oneshot post-next` from cron instead.")
    repo = _repo_root()
    template = repo / "scripts" / "com.oneshot.drip.template.plist"
    if not template.exists():
        raise SystemExit(f"missing template: {template}")

    photos = str(Path(args.folder).expanduser())
    text = (template.read_text()
            .replace("__PYTHON__", sys.executable)
            .replace("__REPO__", str(repo))
            .replace("__PHOTOS_DIR__", photos)
            .replace("__HOUR__", str(args.hour)))

    agents = Path.home() / "Library" / "LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    dest = agents / "com.oneshot.drip.plist"
    dest.write_text(text)
    print(f"Wrote {dest}")

    subprocess.run(["launchctl", "unload", str(dest)], check=False,
                   capture_output=True)
    r = subprocess.run(["launchctl", "load", "-w", str(dest)], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"launchctl load failed: {r.stderr.strip()}")
    print(f"Installed and loaded. The drip posts one queued photo daily at "
          f"{args.hour}:00 (or the next wake). Log: {photos}/.drip.log")
    print("Turn it off with: launchctl unload " + str(dest))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oneshot", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="bootstrap a new account (inbox folder + .env + RUBRIC.md)")
    p.add_argument("folder", nargs="?", default=DEFAULT_FOLDER,
                   help=f"inbox folder to create (default: {DEFAULT_FOLDER})")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("setup-scheduler", help="install the daily-post scheduler (macOS launchd)")
    p.add_argument("folder", nargs="?", default=DEFAULT_FOLDER,
                   help=f"inbox folder the drip reads (default: {DEFAULT_FOLDER})")
    p.add_argument("--hour", type=int, default=21, help="hour of day to post, 0-23 (default: 21)")
    p.set_defaults(func=cmd_setup_scheduler)

    p = sub.add_parser("prep", help="downscale a day's JPEGs into thumbnails for ranking")
    p.add_argument("folder", nargs="?", default=DEFAULT_FOLDER,
                   help=f"folder of JPEGs (default: {DEFAULT_FOLDER})")
    p.add_argument("--day", help="only frames shot on this capture day: YYYY-MM-DD, "
                                 "or 'latest' for the most recent day in the folder")
    p.set_defaults(func=cmd_prep)

    p = sub.add_parser("detail", help="stage-2 sharpness gate: high-detail views of finalists")
    p.add_argument("folder")
    p.add_argument("files", nargs="+", help="finalist JPEG filenames to inspect")
    p.set_defaults(func=cmd_detail)

    p = sub.add_parser("post", help="publish the approved winner to Instagram")
    p.add_argument("folder", nargs="?", default=DEFAULT_FOLDER,
                   help=f"folder of JPEGs (default: {DEFAULT_FOLDER})")
    p.add_argument("--verdict", help="path to verdict.json (default: <folder>/verdict.json)")
    p.add_argument("--env", default=".env", help="env file with IG creds")
    p.add_argument("--yes", action="store_true", help="skip the approval prompt")
    p.add_argument("--force", action="store_true", help="post even if already posted")
    p.set_defaults(func=cmd_post)

    p = sub.add_parser("enqueue", help="curation: add this batch's 8+ frames (with captions) to the drip queue")
    p.add_argument("folder", nargs="?", default=DEFAULT_FOLDER,
                   help=f"folder of JPEGs (default: {DEFAULT_FOLDER})")
    p.add_argument("--verdict", help="path to verdict.json with a 'queue' list (default: <folder>/verdict.json)")
    p.set_defaults(func=cmd_enqueue)

    p = sub.add_parser("post-next", help="drip: post the oldest unposted queued photo (run by the 9pm scheduler)")
    p.add_argument("folder", nargs="?", default=DEFAULT_FOLDER,
                   help=f"folder of JPEGs (default: {DEFAULT_FOLDER})")
    p.add_argument("--env", default=".env", help="env file with IG creds")
    p.add_argument("--force", action="store_true",
                   help="bypass the once-per-day / evening-only guards (manual runs)")
    p.set_defaults(func=cmd_post_next)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
