import json
"""The drip end to end: preflight prepares, post-next reuses, expiry rebuilds."""
import time
from datetime import datetime, timedelta, timezone

import pytest

from oneshot import cli
from oneshot.models import IGConfig
from oneshot.services import ContainerStage, ImageService, PostedLog, Queue
from oneshot.services import publish as pubmod
from oneshot.services.publish import DeleteHandle, _public_item
from tests.conftest import make_jpeg


class FakeIG:
    """Stands in for InstagramPublisher, recording how it was asked to work."""

    def __init__(self, usable=True, fail_staged=False, fail_after_publish=False,
                 fail_always=False, fail_with=RuntimeError("container expired")):
        self.usable = usable
        self.fail_staged = fail_staged
        self.fail_always = fail_always          # fails before publishing, staged or not
        self.fail_after_publish = fail_after_publish
        self.fail_with = fail_with
        self.prepared = 0
        self.publishes = 0                 # how many times a post reached Instagram
        self.publish_attempted = False
        self.staged_per_call = []
        self.caption = None
        self.armed = False
        self.uploads = []                  # delete handles this attempt still owes
        self.released = []                 # everything release() has taken down

    def arm(self):
        self.armed = True

    def adopt(self, items):
        for item in items or []:
            if (item or {}).get("delete"):
                self.uploads.append(item["delete"])

    def disown(self, items):
        for item in items or []:
            handle = (item or {}).get("delete")
            if handle in self.uploads:
                self.uploads.remove(handle)

    def release(self):
        pending, self.uploads = self.uploads, []
        self.released += pending           # cumulative: there can be more than one boundary
        return len(pending)

    @property
    def published_with_staged(self):
        return self.staged_per_call[-1] if self.staged_per_call else None

    def prepare_items(self, images, filenames=None, sleep=None):
        self.prepared += 1
        names = filenames or []
        items = [{"container_id": f"C{i}", "image_url": f"u{i}", "host": "0x0.st",
                  "file": n, "delete": DeleteHandle("0x0.st", "T", url=f"u{i}")}
                 for i, n in enumerate(names)]
        # The real publisher owes a takedown for every image it uploads from the
        # moment it uploads it, and only hands that over when disown() is called.
        self.uploads.extend(i["delete"] for i in items)
        return items

    def staged_still_usable(self, items):
        return self.usable

    def _build(self, n):
        """What _container_for does per image: upload first, THEN the container.

        The fake used to skip the upload, which is why nothing here could see a
        stage discarded without adopting — the paths under test had no uploads
        to orphan. A fake that does not do the thing under test cannot be the
        evidence about it."""
        items = []
        for i in range(n):
            handle = DeleteHandle("0x0.st", "T", url=f"live{i}")
            self.uploads.append(handle)          # owed from the moment it uploads
            items.append({"container_id": f"L{i}", "image_url": f"live{i}",
                          "host": "0x0.st", "delete": handle})
        return items

    def publish_carousel(self, images, caption, staged=None, sleep=None):
        self.publish_attempted = False
        self.adopt(staged)     # as the real one does: staged uploads are ours to delete
        self.staged_per_call.append(staged)
        self.caption = caption
        items = staged or self._build(len(images) or 1)
        if self.fail_always or (staged and self.fail_staged):
            raise self.fail_with               # before publishing
        self.publish_attempted = True          # media_publish has now been sent
        self.publishes += 1
        if self.fail_after_publish:
            raise self.fail_with               # Instagram already has the post
        return {"media_id": "M1", "permalink": "https://instagram.com/p/M1",
                "image_url": "u0", "host": "uguu", "carousel": True,
                "items": [_public_item(i) for i in items]}

    def publish(self, image, caption, sleep=None):
        """The single-image path. Same failure points as the carousel one, or the
        manual command's handling goes untested."""
        self.publish_attempted = False
        self.caption = caption
        self._build(1)
        if self.fail_always:
            raise self.fail_with
        self.publish_attempted = True
        self.publishes += 1
        if self.fail_after_publish:
            raise self.fail_with
        return {"media_id": "M1", "permalink": "p", "image_url": "u", "host": "uguu"}


@pytest.fixture
def carousel(tmp_path, monkeypatch):
    for n in ("A.JPG", "B.JPG"):
        make_jpeg(tmp_path / n, capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([
        {"file": "A.JPG", "score": 9, "caption": "a", "set": "s",
         "carousel_caption": "step right up"},
        {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"},
    ])
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    return ig


def test_preflight_builds_and_records_the_containers(tmp_path, carousel):
    assert cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"]) == 0
    staged = ContainerStage(tmp_path).load("A.JPG", ["A.JPG", "B.JPG"], FakeIG())
    assert [i["file"] for i in staged] == ["A.JPG", "B.JPG"]
    assert carousel.prepared == 1


def test_preflight_is_a_no_op_when_a_fresh_stage_exists(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    assert carousel.prepared == 1


def test_preflight_force_rebuilds(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    cli.main(["preflight", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"])
    assert carousel.prepared == 2


def test_preflight_skips_a_single_post(tmp_path, monkeypatch, capsys):
    make_jpeg(tmp_path / "SOLO.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "SOLO.JPG", "score": 9, "caption": "solo"}])
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    assert cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert "no preflight needed" in capsys.readouterr().out
    assert ig.prepared == 0


def test_post_next_publishes_the_preflighted_containers(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert carousel.prepared == 1                      # nothing rebuilt at post time
    assert [i["container_id"] for i in carousel.published_with_staged] == ["C0", "C1"]
    assert carousel.caption == "step right up"


def test_post_next_rebuilds_when_meta_says_the_containers_are_gone(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    carousel.usable = False
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert carousel.published_with_staged is None      # built fresh instead


def test_post_next_ignores_a_stage_that_aged_out(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    stale = datetime.now(timezone.utc) - timedelta(hours=pubmod.STAGE_SAFE_TTL_HOURS + 1)
    stage = ContainerStage(tmp_path)
    items = stage.load("A.JPG", ["A.JPG", "B.JPG"], FakeIG())
    stage.save("A.JPG", ["A.JPG", "B.JPG"], items, FakeIG(), now=stale)
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert carousel.published_with_staged is None


def test_post_next_retries_from_scratch_when_a_staged_publish_fails(tmp_path, carousel):
    """Only safe because the failure is provably before media_publish."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    carousel.fail_staged = True
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert carousel.staged_per_call[-1] is None        # the retry passed no stage
    assert carousel.publishes == 1                     # and it posted exactly once


def test_a_normal_post_publishes_exactly_once(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"])
    assert carousel.publishes == 1


def test_a_failure_after_the_post_is_live_never_retries(tmp_path, carousel):
    """The blocker. A staged publish that fails AFTER Instagram accepted the post
    must not be retried — the retry is what puts the same carousel up twice."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    carousel.fail_after_publish = True
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 1     # reported as failed
    assert carousel.publishes == 1                                    # NOT twice


def test_a_post_that_may_be_live_is_not_published_again_by_the_next_run(tmp_path, carousel):
    """Not retrying inside the run only moved the duplicate. With nothing logged
    and the entry still queued, the retry slot twenty minutes later published the
    same post again."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    carousel.fail_after_publish = True
    cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"])
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0     # nothing left to do
    assert carousel.publishes == 1


def test_an_uncertain_post_is_recorded_so_the_owner_can_check(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    carousel.fail_after_publish = True
    cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"])

    rec = PostedLog(tmp_path).load()[-1]
    assert rec["media_id"] is None
    assert "outcome_unknown" in rec
    assert rec["files"] == ["A.JPG", "B.JPG"]
    assert Queue(tmp_path).load() == []                    # retired, not left to fire again
    assert ContainerStage(tmp_path).load("A.JPG", ["A.JPG", "B.JPG"], FakeIG()) is None


def test_a_failure_before_publishing_leaves_the_post_queued_to_try_again(tmp_path, carousel):
    """The other half. A genuine pre-publish failure — every image host down, say
    — must NOT retire the entry; tomorrow should try it again."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    carousel.fail_always = True
    carousel.fail_with = RuntimeError("all image hosts failed")

    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 1
    assert carousel.publishes == 0
    assert [e.file for e in Queue(tmp_path).load()] == ["A.JPG"]      # still there for tomorrow
    assert PostedLog(tmp_path).load() == []


def test_a_watchdog_timeout_during_publishing_retires_the_post(tmp_path, carousel):
    """A timeout mid-publish is the case where Instagram has the post and we do
    not have the answer, so it must be treated as maybe-live, not as a failure to
    try again."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    carousel.fail_after_publish = True
    carousel.fail_with = TimeoutError("post-next exceeded its budget")
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 1
    assert carousel.publishes == 1
    assert Queue(tmp_path).load() == []


def test_a_watchdog_timeout_never_retries(tmp_path, carousel):
    """TimeoutError is an OSError is an Exception, so a bare except caught the
    watchdog itself and rebuilt with the budget already spent."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    carousel.fail_staged = True
    carousel.fail_with = TimeoutError("post-next exceeded its budget")
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 1
    assert len(carousel.staged_per_call) == 1          # no second attempt at all


def test_the_real_watchdog_does_not_trigger_a_rebuild(tmp_path, carousel, monkeypatch):
    """End to end through the actual SIGALRM watchdog, not a stand-in."""
    monkeypatch.setattr(cli, "DRIP_TIMEOUT_SECONDS", 1)
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])

    real = carousel.publish_carousel
    calls = []

    def slow(*a, **kw):
        calls.append(kw.get("staged"))     # recorded before the wait, unlike the alarm
        time.sleep(3)
        return real(*a, **kw)

    monkeypatch.setattr(carousel, "publish_carousel", slow)
    started = time.monotonic()
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 1
    assert time.monotonic() - started < 2.5            # the watchdog bounded the run
    assert len(calls) == 1                             # one attempt, no rebuild
    assert carousel.publishes == 0


def test_a_published_carousel_clears_its_stage(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"])
    assert ContainerStage(tmp_path).load("A.JPG", ["A.JPG", "B.JPG"], FakeIG()) is None


def test_a_published_carousel_logs_every_frame_and_empties_the_queue(tmp_path, carousel):
    cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"])
    assert PostedLog(tmp_path).winners() == {"A.JPG", "B.JPG"}
    assert Queue(tmp_path).load() == []
    assert (tmp_path / "posted" / "B.JPG").exists()


def test_post_next_still_posts_a_single_the_old_way(tmp_path, monkeypatch):
    make_jpeg(tmp_path / "SOLO.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "SOLO.JPG", "score": 9, "caption": "quiet street"}])
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert ig.caption == "quiet street"
    assert ig.published_with_staged is None


def test_preflight_runs_before_the_post_and_inside_metas_expiry():
    hour = cli.preflight_hour(21)
    assert hour < 21
    assert 21 - hour < pubmod.CONTAINER_TTL_HOURS


def test_preflight_hour_never_crosses_into_the_previous_day():
    assert cli.preflight_hour(1) == 0


def test_drip_budget_clears_a_rebuild_but_stays_inside_the_retry_slot():
    """The watchdog has to survive a worst-case rebuild without eating the 20-minute
    retry slot, or a slow post costs the retry too."""
    first_retry_minutes = cli.RETRY_OFFSETS[1][0] * 60 + cli.RETRY_OFFSETS[1][1]
    assert cli.DRIP_TIMEOUT_SECONDS < first_retry_minutes * 60
    assert cli.DRIP_TIMEOUT_SECONDS >= 660        # 10 items x 60s polling, plus the parent


def test_the_log_reports_the_shared_canvas(tmp_path, carousel, capsys):
    """The shape of the post has to be visible at runtime without re-rendering it."""
    cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"])
    out = capsys.readouterr().out
    assert "Carousel canvas" in out and "2 frames" in out and "none is cropped" in out


def test_group_canvas_matches_what_the_group_render_produces(tmp_path):
    import io

    from PIL import Image
    land = make_jpeg(tmp_path / "C.JPG", size=(4000, 3000))
    port = make_jpeg(tmp_path / "D.JPG", size=(3000, 4000))
    svc = ImageService()
    rendered = svc.for_instagram_group([land, port])
    assert svc.group_canvas([land, port]) == Image.open(io.BytesIO(rendered[0])).size


# --- outcome_unknown is a new state in the posted log; every reader must take it ---

UNCERTAIN = {
    "day": "2026-08-02", "winner": "A.JPG", "files": ["A.JPG", "B.JPG"],
    "caption": "c", "posted_at": "2026-08-02T21:00:00+00:00",
    "source": "drip", "media_id": None, "outcome_unknown": "connection reset",
}


def test_every_posted_log_reader_handles_a_null_media_id(tmp_path):
    """A null in a record works until something iterates it. These are all the
    somethings."""
    log = PostedLog(tmp_path)
    log.append(dict(UNCERTAIN))

    assert log.winners() == {"A.JPG", "B.JPG"}          # blocks re-queueing every frame
    assert log.last_posted_at() is not None             # counts toward the 12h spacing gate
    assert log.posted_for_day("2026-08-02")["winner"] == "A.JPG"
    assert log.posted_on(datetime(2026, 8, 2, 21, 0, tzinfo=timezone.utc)
                         .astimezone().date())["winner"] == "A.JPG"


def test_an_uncertain_post_blocks_the_drip_gate_for_that_day(tmp_path):
    PostedLog(tmp_path).append(dict(
        UNCERTAIN, posted_at=datetime.now(timezone.utc).isoformat()))
    ok, why = cli.drip_gate(tmp_path, datetime.now().astimezone())
    assert ok is False and "already posted today" in why


def test_an_uncertain_post_is_not_offered_to_the_queue_again(tmp_path):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2))
    make_jpeg(tmp_path / "B.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9, "caption": "a", "set": "s"},
                             {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"}])
    log = PostedLog(tmp_path)
    log.append(dict(UNCERTAIN))
    assert Queue(tmp_path).next_unposted(log.winners()) is None


def test_manual_post_says_the_outcome_was_unknown_not_media_none(tmp_path):
    """The one message a human reads when deciding to re-post a day."""
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2))
    PostedLog(tmp_path).append(dict(UNCERTAIN))
    (tmp_path / "verdict.json").write_text(
        json.dumps({"winner": "A.JPG", "caption": "c", "queue": []}))
    with pytest.raises(SystemExit) as exc:
        cli.main(["post", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    assert "outcome unknown" in str(exc.value)
    assert "media None" not in str(exc.value)


# --- never publish twice, on ANY path ----------------------------------------
# Three rounds of this bug each found a new path because the decision was made per
# raise site. These pin the invariant instead: any exception after the flag is set
# means the post may be live, wherever it came from and whichever command ran.

def _verdict(folder, winner="A.JPG"):
    (folder / "verdict.json").write_text(
        json.dumps({"winner": winner, "caption": "c", "queue": []}))


def test_manual_post_records_an_uncertain_outcome_instead_of_raising(tmp_path, monkeypatch):
    """`oneshot post` is the command the README documents as the daily one, and it
    had the label without the handler — so PublishAttempted only changed the
    exception type and the traceback read like the post had NOT gone through."""
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2))
    _verdict(tmp_path)
    ig = FakeIG(fail_after_publish=True)
    ig.fail_staged = False
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)

    assert cli.main(["post", str(tmp_path), "--yes", "--env", str(tmp_path / ".env")]) == 1
    assert ig.publishes == 1
    rec = PostedLog(tmp_path).load()[-1]
    assert rec["media_id"] is None and rec["source"] == "manual"


def test_manual_post_does_not_publish_again_on_a_second_run(tmp_path, monkeypatch):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2))
    _verdict(tmp_path)
    ig = FakeIG(fail_after_publish=True)
    ig.fail_staged = False
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)

    cli.main(["post", str(tmp_path), "--yes", "--env", str(tmp_path / ".env")])
    with pytest.raises(SystemExit) as exc:      # the already-posted guard catches it
        cli.main(["post", str(tmp_path), "--yes", "--env", str(tmp_path / ".env")])
    assert "outcome unknown" in str(exc.value)
    assert ig.publishes == 1


def test_a_failure_after_publishing_that_is_not_the_publish_call_is_still_maybe_live(
        tmp_path, carousel, monkeypatch):
    """The N2 shape. Clearing the stage is not publishing, runs after the post is
    live, and used to be outside the block — so its failure read as an ordinary
    error and left the entry queued with nothing logged."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])

    def boom(self, cover):
        raise OSError("disk full")

    monkeypatch.setattr(ContainerStage, "clear", boom)
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 1
    assert carousel.publishes == 1

    rec = PostedLog(tmp_path).load()[-1]
    assert rec["media_id"] is None and "outcome_unknown" in rec
    assert Queue(tmp_path).load() == []          # retired, so no second run picks it up


def test_the_uncertain_record_is_written_even_if_the_stage_cannot_be_cleared(
        tmp_path, carousel, monkeypatch):
    """The log entry is what prevents the repeat; clearing the stage is only
    housekeeping and must not be able to pre-empt it."""
    cli.main(["preflight", str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"])
    carousel.fail_after_publish = True
    monkeypatch.setattr(ContainerStage, "clear",
                        lambda self, cover: (_ for _ in ()).throw(OSError("disk full")))
    cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"])
    assert len(PostedLog(tmp_path).load()) == 1


@pytest.mark.parametrize("command", ["post", "post-next"])
def test_no_command_that_can_publish_leaves_the_post_repeatable(tmp_path, monkeypatch, command):
    """Enumerated on purpose. Every command that can reach media_publish must
    record the attempt, or that command is the next path this bug takes."""
    for n in ("A.JPG", "B.JPG"):
        make_jpeg(tmp_path / n, capture=datetime(2026, 8, 2))
    _verdict(tmp_path)
    Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9, "caption": "a", "set": "s"},
                             {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"}])
    ig = FakeIG(fail_after_publish=True)
    ig.fail_staged = False
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)

    argv = ([command, str(tmp_path), "--env", str(tmp_path / ".env"), "--yes"]
            + ([] if command == "post" else ["--force"]))
    assert cli.main(argv) == 1
    assert ig.publishes == 1
    assert PostedLog(tmp_path).load(), f"{command} left nothing in the posted log"
    assert PostedLog(tmp_path).load()[-1]["media_id"] is None


def _calls_of(module, name):
    """Every enclosing function that calls `name`, with module scope reported as
    "<module>" rather than going unseen.

    Walking only FunctionDef bodies misses a call at module scope, and
    `_PUB = _publisher(env)` as a cached publisher is an ordinary thing for
    someone to write — it would bypass the boundary at import time and the check
    would stay green."""
    import ast
    import inspect

    found = []

    def visit(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, child.name)
                continue
            if isinstance(child, ast.Call):
                func = child.func
                if name in (getattr(func, "id", None), getattr(func, "attr", None)):
                    found.append(scope)
            visit(child, scope)

    visit(ast.parse(inspect.getsource(module)), "<module>")
    return found


# The latch whitelist in tests/test_carousel_publish.py is permissive about WHERE
# publish_attempted may be assigned, and is only safe to be because WHAT VALUE is
# assigned is covered behaviourally by the tests beside it in that file. The two
# halves are one check; weakening either silently unsafes the other. The note is
# written in both files, naming the other, because the dependency is between
# files and nothing in either one would otherwise show it.


def test_a_publisher_can_only_be_obtained_inside_the_boundary():
    """The claim the whole design rests on: nothing that can publish runs outside
    publish_attempt. Only publish and publish_carousel can publish, both are
    methods on a publisher, and a publisher has exactly one construction site
    reached from exactly one place — so code that cannot obtain a publisher
    cannot publish."""
    # A set, not a list: two legitimate calls inside publish_attempt — an if/else
    # on the env path, say — would fail list equality and report "outside the
    # boundary in set()", sending the next reader after a culprit that is not there.
    outside = set(_calls_of(cli, "_publisher")) - {"publish_attempt"}
    assert not outside, (
        f"_publisher is reachable outside the boundary in {outside}; that code "
        "could publish without its outcome being classified"
    )


def test_a_publisher_is_constructed_in_exactly_one_place():
    """The other link in the chain. A second construction site would let a caller
    skip _publisher entirely, which is the residual gap this closes.

    Scans EVERY module in the package, not just cli and publish. Checking the two
    modules that happen to mention InstagramPublisher today makes the check a
    description of the current import graph rather than a rule: a new module —
    a scheduler, a retry helper, a second entry point — is exactly where someone
    would build their own publisher, and it is the one place the old version of
    this test could not look.

    What this CANNOT see is a publisher built outside the repo entirely. Nothing
    static can. That case is closed at runtime instead, by arming: see
    test_an_unarmed_publisher_refuses_to_publish in tests/test_host_retention.py."""
    import importlib
    import pkgutil

    import oneshot

    offenders = {}
    for mod in pkgutil.walk_packages(oneshot.__path__, prefix="oneshot."):
        module = importlib.import_module(mod.name)
        allowed = {"_publisher"} if module is cli else set()
        try:
            extra = set(_calls_of(module, "InstagramPublisher")) - allowed
        except (OSError, TypeError):
            continue                       # no source to read; nothing to check
        if extra:
            offenders[mod.name] = extra

    assert not offenders, (
        f"publisher construction sites outside cli._publisher: {offenders}; "
        "code that builds its own publisher can publish without the boundary "
        "classifying the outcome"
    )
