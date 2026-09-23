from __future__ import annotations

import argparse
import signal
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import load_env, photos_dir
from .models import MAX_CAROUSEL_ITEMS, IGConfig, Verdict
from .services.publish import CONTAINER_TTL_HOURS, PublishAttempted
from .services import (
    AlreadyReleased, ContainerStage, ImageService, InstagramPublisher, PostedLog, Queue,
    TokenStore,
    build_session, capture_time, prep,
)

DEFAULT_FOLDER = photos_dir()
QUEUE_SCORE_MIN = 8.0
# The drip's ceiling has to clear the slowest honest run and still leave the
# 20-minute retry slot free. A preflighted carousel publishes in seconds; one
# that has to rebuild its containers can take ten minutes, so 15 is the budget.
DRIP_TIMEOUT_SECONDS = 900
# Preflight runs hours before the post and is in nobody's way, so it gets room.
PREFLIGHT_TIMEOUT_SECONDS = 1800
DEFAULT_PREFLIGHT_LEAD_HOURS = 3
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


_ORDINAL_SUFFIX = {1: "st", 2: "nd", 3: "rd"}


def _ordinal(n: int) -> str:
    """11th, 12th and 13th break the last-digit rule, hence the teens check."""
    suffix = "th" if 10 <= n % 100 <= 20 else _ORDINAL_SUFFIX.get(n % 10, "th")
    return f"{n}{suffix}"


def notify_posted(folder: Path, subject: str | None, pub) -> None:
    """Say that a post went out, and WHICH post of the day it is.

    The count is the point. "Posted" would not have caught the day this account
    published several times over; "3rd post today" would have, from the desktop,
    without anyone reading a log. It is read from the posted log, which does not
    yet contain this post — so the ordinal is what is already there plus one.

    Best effort, and deliberately so: this runs after the post is already on
    Instagram, so a broken log or a missing notifier must not turn a successful
    post into a failure."""
    try:
        record = pub.last_record or {}
        nth = PostedLog(folder).posted_count_on(datetime.now().astimezone().date()) + 1
        line = " · ".join(p for p in (
            subject, f"{_ordinal(nth)} post today", f"via {record.get('host', '?')}") if p)
        permalink = record.get("permalink")
        notify(f"oneshot · {pub.cfg.user_id}",
               f"{line}\n{permalink}" if permalink else line)
    except Exception:
        pass


def schedule_entries(hour: int, offsets=None) -> list[tuple[int, int]]:
    """The scheduled slot plus retries, clamped to the same calendar day: the
    once-per-day gate is what makes a retry a no-op, so a slot that crossed
    midnight would read as a fresh day and post twice."""
    return [(hour + dh, dm) for dh, dm in (offsets or RETRY_OFFSETS) if hour + dh <= 23]


def render_schedule(hour: int) -> str:
    rows = []
    for h, m in schedule_entries(hour):
        rows.append("        <dict>\n"
                    f"            <key>Hour</key><integer>{h}</integer>\n"
                    f"            <key>Minute</key><integer>{m}</integer>\n"
                    "        </dict>")
    return "\n".join(rows)


def _publisher(env_path: str) -> InstagramPublisher:
    """Refreshed credentials and a timeout-bounded session."""
    http = build_session()
    env = load_env(env_path)
    cfg = IGConfig.from_env(env)
    store = TokenStore()
    tok = store.refresh_if_stale(store.load(cfg.access_token), http)
    return InstagramPublisher(IGConfig(cfg.user_id, tok.access_token), http,
                              imgbb_key=env.get("IMGBB_API_KEY"),
                              catbox_userhash=env.get("CATBOX_USERHASH"))


@contextmanager
def publish_attempt(env_path: str, folder: Path | None = None, subject: str | None = None):
    """Owns one publishing attempt, and decides at the boundary whether the post
    may be live.

    Three rounds of this bug class each found a new path, because the decision was
    being made per raise site and every new step had to remember to make it. The
    invariant is simpler than any of those handlers: ANY exception leaving this
    block after media_publish was sent means the post may already be up, whatever
    raised it and whether or not it was publishing at the time — a stage write, a
    log line, the watchdog. Deciding here, from the flag, is what stops a fourth
    path existing: code added inside the block is covered without knowing it."""
    pub = _publisher(env_path)
    pub.publish_attempted = False    # the one place the latch is reset
    pub.arm()                        # and the one place publishing is permitted
    try:
        yield pub
    except PublishAttempted:
        raise
    except Exception as exc:
        if pub.publish_attempted:
            raise PublishAttempted(str(exc)) from exc
        raise
    else:
        # Success, and the same argument as the classification above: the two
        # places that PRINT a success are two call sites against a general
        # requirement, and a third command added later would post silently.
        # Deciding here, from the flag, is what makes that impossible.
        if pub.publish_attempted and folder is not None:
            notify_posted(folder, subject, pub)
    finally:
        # Every image this attempt put on a public host comes down here, on the
        # way out of every path — success, failure, or maybe-live. It is the same
        # argument as the classification above: a cleanup that each exit has to
        # remember is a cleanup that the next exit forgets. release() cannot
        # raise, so it cannot change which of those three happened.
        try:
            freed = pub.release()
            if freed:
                print(f"  (deleted {freed} public upload(s))", flush=True)
        except BaseException:
            pass    # including the watchdog: see release()


def _publish(images: ImageService, winner_path: Path, caption: str, env_path: str,
             folder: Path | None = None) -> dict:
    with publish_attempt(env_path, folder, winner_path.name) as pub:
        image = images.for_instagram(winner_path)
        print(f"Staged {winner_path.name} ({len(image) // 1024} KB). Publishing…")
        return pub.publish(image, caption)


def record_uncertain(folder: Path, exc: Exception, *, day, winner, files,
                     caption, source) -> None:
    """Retire a post whose outcome we cannot determine.

    Instagram may have it and there is no way to ask. Logging it as published is
    the safe direction: a post we skip costs one day, a duplicate is on the
    account for good, and this account posts once a day precisely because it would
    rather miss than misfire. The null media_id and outcome_unknown are what tell
    the owner to go and look."""
    # The log entry is what stops the post being offered again, so it is written
    # first and nothing is allowed to run before it. Clearing the stage is
    # housekeeping — a stage that survives is refused on age or status anyway, and
    # letting it fail here would cost the record that actually prevents a repeat.
    PostedLog(folder).append({
        "day": day,
        "winner": winner,
        "files": list(files),
        "caption": caption,
        "posted_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "media_id": None,
        "outcome_unknown": str(exc),
    })
    try:
        ContainerStage(folder).clear(winner, AlreadyReleased())
    except Exception as clear_exc:
        print(f"  (could not clear the preflight stage: {clear_exc})", flush=True)
    print(f"UNCERTAIN for {winner}: {exc}. It may have published — not retrying. "
          f"Check the account.", flush=True)
    notify("oneshot post uncertain", f"{winner} may have posted — check the account")


def _announce_shape(images: ImageService, queue: Queue, entry) -> None:
    """Report the shape of the post and how much of it is matte.

    No single frame decides this: the canvas is sized to hold every frame at equal
    area, so a landscape and a portrait item get the same presence and neither is
    cropped. Someone wondering why a post came out square should find the answer
    here rather than reverse-engineering the renderer."""
    w, h = images.group_canvas([queue.dir / f for f in entry.files])
    shape = "square" if w == h else ("landscape" if w > h else "portrait")
    print(f"Carousel canvas {w}x{h}px ({shape}), shared by all {len(entry.files)} frames; "
          f"none is cropped, the rest is matte.")


def _publish_entry(images: ImageService, queue: Queue, entry, folder: Path,
                   env_path: str) -> dict:
    """Publish one queued post, single or carousel.

    A carousel prefers containers built by an earlier `preflight` run. Meta
    expires containers 24 hours after creation, so before trusting them we ask
    Meta for each one's status rather than assuming the clock was kind; anything
    not FINISHED or PUBLISHED means the stage is thrown away and rebuilt. If a
    staged publish still fails, we rebuild once from scratch — a stale container
    must cost a slower post, never a broken one."""
    paths = [queue.dir / f for f in entry.files]
    if not entry.is_carousel:
        return _publish(images, paths[0], entry.post_caption, env_path, folder)

    _announce_shape(images, queue, entry)
    stage = ContainerStage(folder)
    with publish_attempt(env_path, folder, entry.file) as pub:
        staged = stage.load(entry.file, entry.files)
        if staged and not pub.staged_still_usable(staged):
            print("Preflight containers are no longer usable — rebuilding.")
            stage.clear(entry.file, pub)     # expired containers, but the images are still up
            staged = None

        print(f"Publishing carousel of {len(paths)} "
              f"({'preflighted' if staged else 'building containers now'})…")
        try:
            record = pub.publish_carousel(
                [] if staged else images.for_instagram_group(paths),
                entry.post_caption, staged=staged)
        except TimeoutError:
            raise            # the budget is spent; never start a second pass
        except Exception:
            # The retry decision only. Labelling is the context manager's job, so
            # every re-raise here is still classified from the flag.
            if pub.publish_attempted or not staged:
                raise
            print("Staged carousel failed before publishing — rebuilding containers, one retry.")
            stage.clear(entry.file, pub)
            record = pub.publish_carousel(images.for_instagram_group(paths), entry.post_caption)
        # Inside the block: a failure here is still maybe-live. And this clear is
        # the one that matters for retention — when `staged` was None because the
        # stage had aged out or its file list had changed, the record is still on
        # disk with live uploads behind it, and this is what destroys it.
        stage.clear(entry.file, pub)
        return record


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
        # "media None" is the least helpful thing to say in the one message a
        # human reads while deciding whether to post that day again.
        detail = ("outcome unknown, check the account first"
                  if prior.get("outcome_unknown")
                  else f"media {prior.get('media_id')}")
        raise SystemExit(
            f"already posted the {day} photo ({prior.get('winner')}, {detail}). "
            f"Use --force to re-post that day."
        )

    if not args.yes and not _confirm(v, winner_path):
        print("Skipped. No post is better than a bad post.")
        return 0

    try:
        record = _publish(ImageService(), winner_path, v.caption, args.env, folder)
    except PublishAttempted as exc:
        record_uncertain(folder, exc, day=day, winner=v.winner, files=[v.winner],
                         caption=v.caption, source="manual")
        return 1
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
    carousels = [e for e in added if e.is_carousel]
    print(f"Queued {len(added)} post(s) into {queue.dir}:")
    for e in added:
        kind = f"  CAROUSEL x{len(e.files)}" if e.is_carousel else ""
        print(f"  {e.file}  [{e.score}]  shot {e.capture_date}  — {e.caption}{kind}")
        if e.is_carousel:
            print(f"      with: {', '.join(e.files[1:])}")
            print(f"      caption: {e.post_caption}")
    missing = [e.file for e in carousels if not e.carousel_caption]
    if missing:
        print(f"  ({len(missing)} carousel(s) have no 'carousel_caption' and fall back to the "
              f"cover's line: {', '.join(missing)}. Add one — see RUBRIC.md.)")
    if queue.overflow:
        print(f"  ({len(queue.overflow)} above the {MAX_CAROUSEL_ITEMS}-frame carousel limit, "
              f"not queued: {', '.join(queue.overflow)})")
    framed = sum(len(e.files) for e in added) + len(queue.overflow)
    skipped = len(eligible) - framed
    if skipped:
        print(f"  ({skipped} skipped: already queued/posted, or a near-dupe of one)")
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

    for name in entry.files:
        if not (queue.dir / name).exists():
            raise SystemExit(f"queued file missing from queue/: {queue.dir / name}")

    try:
        with watchdog(DRIP_TIMEOUT_SECONDS):
            record = _publish_entry(ImageService(), queue, entry, folder, args.env)
    except PublishAttempted as exc:
        record_uncertain(folder, exc, day=entry.capture_date, winner=entry.file,
                         files=entry.files, caption=entry.post_caption, source="drip")
        queue.mark_posted(entry)
        return 1
    except Exception as exc:
        print(f"Drip FAILED for {entry.file}: {exc}", flush=True)
        notify("oneshot drip failed", f"{entry.file}: {exc}")
        return 1

    record.update({
        "day": entry.capture_date,
        "winner": entry.file,
        "files": list(entry.files),
        "caption": entry.post_caption,
        "posted_at": datetime.now(timezone.utc).isoformat(),
        "source": "drip",
    })
    PostedLog(folder).append(record)
    queue.mark_posted(entry)
    print(f"Posted {entry.file}. media_id={record['media_id']} (via {record.get('host', '?')})")
    if record.get("permalink"):
        print(record["permalink"])
    return 0


def cmd_preflight(args) -> int:
    """Build the next carousel's item containers ahead of the drip window.

    This is what keeps post time cheap: the render, the host upload, the container
    creation and the polling all happen here, hours early, so the drip itself is
    one parent container and one publish call. Safe to run repeatedly — a stage
    that is still fresh is left alone."""
    folder = Path(args.folder).expanduser()
    queue = Queue(folder)
    entry = queue.next_unposted(PostedLog(folder).winners())
    if not entry:
        print("Queue empty — nothing to prepare.")
        return 0
    if not entry.is_carousel:
        print(f"Next post is a single ({entry.file}) — no preflight needed.")
        return 0

    stage = ContainerStage(folder)
    if stage.load(entry.file, entry.files) and not args.force:
        print(f"{entry.file}: containers already prepared and still fresh.")
        return 0

    paths = [queue.dir / f for f in entry.files]
    for path in paths:
        if not path.exists():
            raise SystemExit(f"queued file missing from queue/: {path}")

    svc = ImageService()
    _announce_shape(svc, queue, entry)
    try:
        with watchdog(PREFLIGHT_TIMEOUT_SECONDS), publish_attempt(args.env) as pub:
            images = svc.for_instagram_group(paths)
            items = pub.prepare_items(images, entry.files)
            for item in items:
                print(f"  {item['file']}: container {item['container_id']} via {item['host']}")
            # --force over a live stage displaces containers whose uploads are
            # still up; save hands them back so this run takes them down.
            stage.save(entry.file, entry.files, items, pub)
            pub.disown(items)    # on disk now; the run that posts them deletes them
    except Exception as exc:
        print(f"Preflight FAILED for {entry.file}: {exc}", flush=True)
        notify("oneshot preflight failed", f"{entry.file}: {exc}")
        return 1

    print(f"Prepared {len(items)} container(s) for {entry.file}. "
          f"They expire in {CONTAINER_TTL_HOURS}h; the drip rebuilds if they age out.")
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


def preflight_hour(post_hour: int, lead: int = DEFAULT_PREFLIGHT_LEAD_HOURS) -> int:
    """A few hours before the post, never crossing midnight backwards — an earlier
    calendar day would put the containers past Meta's 24h expiry by post time."""
    return max(0, post_hour - lead)


def _install(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text)
    print(f"Wrote {dest}")
    subprocess.run(["launchctl", "unload", str(dest)], check=False, capture_output=True)
    r = subprocess.run(["launchctl", "load", "-w", str(dest)], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"launchctl load failed: {r.stderr.strip()}")


def cmd_setup_scheduler(args) -> int:
    if sys.platform != "darwin":
        raise SystemExit("setup-scheduler is macOS-only (launchd). "
                         "On Linux, run `oneshot preflight` then `oneshot post-next` "
                         "from cron instead.")
    repo = _repo_root()
    if not 0 <= args.hour <= 23:
        raise SystemExit(f"--hour must be 0-23, got {args.hour}")

    photos = str(Path(args.folder).expanduser())
    pre_hour = preflight_hour(args.hour)

    def render(name: str) -> str:
        template = repo / "scripts" / name
        if not template.exists():
            raise SystemExit(f"missing template: {template}")
        return (template.read_text()
                .replace("__PYTHON__", sys.executable)
                .replace("__REPO__", str(repo))
                .replace("__PHOTOS_DIR__", photos)
                .replace("__SCHEDULE__", render_schedule(args.hour))
                .replace("__PREFLIGHT_SCHEDULE__", render_schedule(pre_hour, ((0, 0),)))
                .replace("__PREFLIGHT_HOUR__", str(pre_hour))
                .replace("__HOUR__", str(args.hour)))

    agents = Path.home() / "Library" / "LaunchAgents"
    drip = agents / "com.oneshot.drip.plist"
    pre = agents / "com.oneshot.preflight.plist"
    _install(drip, render("com.oneshot.drip.template.plist"))
    _install(pre, render("com.oneshot.preflight.template.plist"))

    slots = ", ".join(f"{h:02d}:{m:02d}" for h, m in schedule_entries(args.hour))
    print(f"Installed. Posts one queued photo daily at {args.hour}:00 (or next wake). "
          f"Retry slots: {slots}. Log: {photos}/.drip.log")
    print(f"Carousel containers are pre-built at {pre_hour:02d}:00 so the post itself stays "
          f"inside its {DRIP_TIMEOUT_SECONDS // 60}-minute budget.")
    print(f"Turn it off with: launchctl unload {drip} {pre}")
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

    p = sub.add_parser("preflight", help="pre-build the next carousel's containers "
                                        "(run by the scheduler, hours before the post)")
    folder_arg(p, "inbox folder the drip reads")
    p.add_argument("--env", default=".env", help="env file with IG creds")
    p.add_argument("--force", action="store_true", help="rebuild even if a fresh stage exists")
    p.set_defaults(func=cmd_preflight)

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
