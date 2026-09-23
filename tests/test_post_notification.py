"""A desktop notification on every successful post, and it says WHICH post of the day.

`notify()` was wired only to failures, so silence meant success. That is the wrong
default for this account: the day it published several times over, nothing on the
desktop said so. "Posted" would still not have said so. "3rd post today" would.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from oneshot import cli
from oneshot.models import IGConfig
from oneshot.services import PostedLog, Queue
from oneshot.services import publish as pubmod
from tests.conftest import make_jpeg
from tests.test_carousel_drip import FakeIG


@pytest.fixture
def notes(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "notify", lambda title, msg: seen.append((title, msg)))
    return seen


@pytest.fixture
def queued(tmp_path, monkeypatch):
    for n in ("A.JPG", "B.JPG"):
        make_jpeg(tmp_path / n, capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([
        {"file": "A.JPG", "score": 9, "caption": "a", "set": "s", "carousel_caption": "tie"},
        {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"},
    ])
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    return ig


def _logged(tmp_path, n, day=None):
    """n posts already on the log for today."""
    when = day or datetime.now().astimezone()
    log = PostedLog(tmp_path)
    for i in range(n):
        log.append({"day": "2026-08-02", "winner": f"OLD{i}.JPG", "media_id": f"M{i}",
                    "posted_at": (when - timedelta(minutes=i + 1)).isoformat()})


# --------------------------------------------------------------------------
# It fires, and it counts
# --------------------------------------------------------------------------

def test_a_successful_post_notifies_with_the_filename_host_and_permalink(tmp_path, queued, notes):
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
    assert len(notes) == 1
    title, body = notes[0]
    assert "17841400000000000" in title, "the title names the account"
    assert "A.JPG" in body and "via uguu" in body
    assert "https://instagram.com/p/M1" in body


@pytest.mark.parametrize("already,expected", [
    (0, "1st post today"), (1, "2nd post today"), (2, "3rd post today"),
    (3, "4th post today"), (10, "11th post today"), (20, "21st post today"),
])
def test_the_notification_counts_the_day(tmp_path, queued, notes, already, expected):
    """The count is the whole feature. This post is not on the log yet when the
    notification is built, so the ordinal is what is already there plus one."""
    _logged(tmp_path, already)
    cli.main(["post-next", str(tmp_path), "--force"])
    assert expected in notes[-1][1]


def test_yesterdays_posts_do_not_count(tmp_path, queued, notes):
    _logged(tmp_path, 3, day=datetime.now().astimezone() - timedelta(days=1))
    cli.main(["post-next", str(tmp_path), "--force"])
    assert "1st post today" in notes[-1][1]


def test_an_unknown_outcome_counts_toward_the_day(tmp_path, queued, notes):
    """It may be live. Calling the next one the first post of the day would be
    wrong in the direction this notification exists to catch."""
    PostedLog(tmp_path).append({"day": "2026-08-02", "winner": "X.JPG", "media_id": None,
                                "outcome_unknown": "timeout",
                                "posted_at": datetime.now().astimezone().isoformat()})
    cli.main(["post-next", str(tmp_path), "--force"])
    assert "2nd post today" in notes[-1][1]


# --------------------------------------------------------------------------
# It fires at the BOUNDARY, not at the print sites
# --------------------------------------------------------------------------

def test_a_new_command_cannot_publish_without_notifying(tmp_path, notes, monkeypatch):
    """The requirement is general, so the guard is at the boundary. This stands in
    for a command nobody has written yet: it publishes inside publish_attempt and
    never asks to notify. If the notification lived at the two success prints,
    this would post in silence."""
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    with cli.publish_attempt("env", tmp_path, "NEW.JPG") as pub:
        pub.publish(b"img", "caption")          # the whole of the new command
    assert len(notes) == 1
    assert "NEW.JPG" in notes[0][1] and "1st post today" in notes[0][1]


def test_nothing_published_means_no_notification(tmp_path, notes, monkeypatch):
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    with cli.publish_attempt("env", tmp_path, "NEW.JPG"):
        pass                                     # e.g. preflight: uploads, never publishes
    assert notes == []


def test_preflight_does_not_notify(tmp_path, queued, notes):
    assert cli.main(["preflight", str(tmp_path)]) == 0
    assert notes == []


# --------------------------------------------------------------------------
# It does not change any outcome
# --------------------------------------------------------------------------

def test_a_failed_post_gets_the_failure_notification_only(tmp_path, monkeypatch, notes):
    ig = FakeIG(fail_always=True)
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    for n in ("A.JPG",):
        make_jpeg(tmp_path / n, capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9, "caption": "a"}])
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 1
    assert len(notes) == 1
    assert "failed" in notes[0][0].lower()
    assert "post today" not in notes[0][1], "no success notification for a post that failed"


def test_a_maybe_live_post_keeps_its_own_notification(tmp_path, monkeypatch, notes):
    """The uncertain notification is not folded in: it says something different
    and it is the one that asks a human to go and look."""
    ig = FakeIG(fail_after_publish=True)
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9, "caption": "a"}])
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 1
    assert len(notes) == 1
    assert "uncertain" in notes[0][0].lower()
    assert "post today" not in notes[0][1]


def test_a_broken_log_cannot_break_a_successful_post(tmp_path, queued, notes, monkeypatch):
    """This runs after the post is already on Instagram. Nothing it does may turn
    a success into a failure, so the count is read inside a guard.

    The failure is injected at the count rather than by corrupting .posted.json,
    because a corrupt log already takes cmd_post_next down at winners() long
    before anything publishes — PostedLog.load() has no guard, unlike
    ContainerStage._all(). That is pre-existing and out of this change's scope;
    this test is about the notification, which must not add a second way to
    fail."""
    monkeypatch.setattr(PostedLog, "posted_count_on",
                        lambda self, day: (_ for _ in ()).throw(ValueError("bad log")))
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
    assert notes == [], "the notification is skipped, the post still succeeds"


def test_a_broken_notifier_cannot_break_a_successful_post(tmp_path, queued, monkeypatch):
    monkeypatch.setattr(cli, "notify",
                        lambda *a: (_ for _ in ()).throw(OSError("osascript missing")))
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0


# --------------------------------------------------------------------------
# The contract the fake mirrors, pinned on the real object
# --------------------------------------------------------------------------

def test_the_real_publisher_leaves_its_record_behind():
    """FakeIG sets last_record because InstagramPublisher does. Asserting it only
    on the fake would make the fake the evidence for its own fidelity."""
    class Resp:
        def __init__(self, j): self._j = j
        status_code = 200
        def json(self): return self._j
        def raise_for_status(self): pass

    class HTTP:
        def post(self, url, params=None, **kw): return Resp({"id": "M9"})
        def get(self, url, params=None, **kw):
            return Resp({"status_code": "FINISHED", "permalink": "https://instagram.com/p/M9"})

    pub = pubmod.InstagramPublisher(IGConfig("1", "T"), HTTP())
    pub.arm()
    assert pub.last_record is None
    pubmod.host_chain_original = pubmod.host_chain
    pubmod.host_chain = lambda *a, **k: [("fake", lambda d, h, f: pubmod.Upload("u", "fake"))]
    try:
        record = pub.publish(b"img", "cap")
    finally:
        pubmod.host_chain = pubmod.host_chain_original
    assert pub.last_record is record
    assert record["media_id"] == "M9"
