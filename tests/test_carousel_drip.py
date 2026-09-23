"""The drip end to end: preflight prepares, post-next reuses, expiry rebuilds."""
import time
from datetime import datetime, timedelta, timezone

import pytest

from oneshot import cli
from oneshot.models import IGConfig
from oneshot.services import ContainerStage, ImageService, PostedLog, Queue
from oneshot.services import publish as pubmod
from tests.conftest import make_jpeg


class FakeIG:
    """Stands in for InstagramPublisher, recording how it was asked to work."""

    def __init__(self, usable=True, fail_staged=False, fail_after_publish=False,
                 fail_with=RuntimeError("container expired")):
        self.usable = usable
        self.fail_staged = fail_staged
        self.fail_after_publish = fail_after_publish
        self.fail_with = fail_with
        self.prepared = 0
        self.publishes = 0                 # how many times a post reached Instagram
        self.publish_attempted = False
        self.staged_per_call = []
        self.caption = None

    @property
    def published_with_staged(self):
        return self.staged_per_call[-1] if self.staged_per_call else None

    def prepare_items(self, images, filenames=None, sleep=None):
        self.prepared += 1
        names = filenames or []
        return [{"container_id": f"C{i}", "image_url": f"u{i}", "host": "uguu", "file": n}
                for i, n in enumerate(names)]

    def staged_still_usable(self, items):
        return self.usable

    def publish_carousel(self, images, caption, staged=None, sleep=None):
        self.publish_attempted = False
        self.staged_per_call.append(staged)
        self.caption = caption
        if staged and self.fail_staged:
            raise self.fail_with               # before publishing
        self.publish_attempted = True          # media_publish has now been sent
        self.publishes += 1
        if staged and self.fail_after_publish:
            raise self.fail_with               # Instagram already has the post
        return {"media_id": "M1", "permalink": "https://instagram.com/p/M1",
                "image_url": "u0", "host": "uguu", "carousel": True}

    def publish(self, image, caption, sleep=None):
        self.caption = caption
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
    assert cli.main(["preflight", str(tmp_path)]) == 0
    staged = ContainerStage(tmp_path).load("A.JPG", ["A.JPG", "B.JPG"])
    assert [i["file"] for i in staged] == ["A.JPG", "B.JPG"]
    assert carousel.prepared == 1


def test_preflight_is_a_no_op_when_a_fresh_stage_exists(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path)])
    cli.main(["preflight", str(tmp_path)])
    assert carousel.prepared == 1


def test_preflight_force_rebuilds(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path)])
    cli.main(["preflight", str(tmp_path), "--force"])
    assert carousel.prepared == 2


def test_preflight_skips_a_single_post(tmp_path, monkeypatch, capsys):
    make_jpeg(tmp_path / "SOLO.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "SOLO.JPG", "score": 9, "caption": "solo"}])
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    assert cli.main(["preflight", str(tmp_path)]) == 0
    assert "no preflight needed" in capsys.readouterr().out
    assert ig.prepared == 0


def test_post_next_publishes_the_preflighted_containers(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path)])
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
    assert carousel.prepared == 1                      # nothing rebuilt at post time
    assert [i["container_id"] for i in carousel.published_with_staged] == ["C0", "C1"]
    assert carousel.caption == "step right up"


def test_post_next_rebuilds_when_meta_says_the_containers_are_gone(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path)])
    carousel.usable = False
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
    assert carousel.published_with_staged is None      # built fresh instead


def test_post_next_ignores_a_stage_that_aged_out(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path)])
    stale = datetime.now(timezone.utc) - timedelta(hours=pubmod.STAGE_SAFE_TTL_HOURS + 1)
    stage = ContainerStage(tmp_path)
    items = stage.load("A.JPG", ["A.JPG", "B.JPG"])
    stage.save("A.JPG", ["A.JPG", "B.JPG"], items, now=stale)
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
    assert carousel.published_with_staged is None


def test_post_next_retries_from_scratch_when_a_staged_publish_fails(tmp_path, carousel):
    """Only safe because the failure is provably before media_publish."""
    cli.main(["preflight", str(tmp_path)])
    carousel.fail_staged = True
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
    assert carousel.staged_per_call[-1] is None        # the retry passed no stage
    assert carousel.publishes == 1                     # and it posted exactly once


def test_a_normal_post_publishes_exactly_once(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path)])
    cli.main(["post-next", str(tmp_path), "--force"])
    assert carousel.publishes == 1


def test_a_failure_after_the_post_is_live_never_retries(tmp_path, carousel):
    """The blocker. A staged publish that fails AFTER Instagram accepted the post
    must not be retried — the retry is what puts the same carousel up twice."""
    cli.main(["preflight", str(tmp_path)])
    carousel.fail_after_publish = True
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 1     # reported as failed
    assert carousel.publishes == 1                                    # NOT twice


def test_a_watchdog_timeout_never_retries(tmp_path, carousel):
    """TimeoutError is an OSError is an Exception, so a bare except caught the
    watchdog itself and rebuilt with the budget already spent."""
    cli.main(["preflight", str(tmp_path)])
    carousel.fail_staged = True
    carousel.fail_with = TimeoutError("post-next exceeded its budget")
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 1
    assert len(carousel.staged_per_call) == 1          # no second attempt at all


def test_the_real_watchdog_does_not_trigger_a_rebuild(tmp_path, carousel, monkeypatch):
    """End to end through the actual SIGALRM watchdog, not a stand-in."""
    monkeypatch.setattr(cli, "DRIP_TIMEOUT_SECONDS", 1)
    cli.main(["preflight", str(tmp_path)])

    real = carousel.publish_carousel
    calls = []

    def slow(*a, **kw):
        calls.append(kw.get("staged"))     # recorded before the wait, unlike the alarm
        time.sleep(3)
        return real(*a, **kw)

    monkeypatch.setattr(carousel, "publish_carousel", slow)
    started = time.monotonic()
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 1
    assert time.monotonic() - started < 2.5            # the watchdog bounded the run
    assert len(calls) == 1                             # one attempt, no rebuild
    assert carousel.publishes == 0


def test_a_published_carousel_clears_its_stage(tmp_path, carousel):
    cli.main(["preflight", str(tmp_path)])
    cli.main(["post-next", str(tmp_path), "--force"])
    assert ContainerStage(tmp_path).load("A.JPG", ["A.JPG", "B.JPG"]) is None


def test_a_published_carousel_logs_every_frame_and_empties_the_queue(tmp_path, carousel):
    cli.main(["post-next", str(tmp_path), "--force"])
    assert PostedLog(tmp_path).winners() == {"A.JPG", "B.JPG"}
    assert Queue(tmp_path).load() == []
    assert (tmp_path / "posted" / "B.JPG").exists()


def test_post_next_still_posts_a_single_the_old_way(tmp_path, monkeypatch):
    make_jpeg(tmp_path / "SOLO.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "SOLO.JPG", "score": 9, "caption": "quiet street"}])
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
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
    cli.main(["post-next", str(tmp_path), "--force"])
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
