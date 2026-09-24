"""Regression tests for the failure that silenced the drip for eight days:
an untimed request hung forever, and launchd will not start the next firing
while the previous one is alive."""
import signal
import time
from types import SimpleNamespace

import pytest

from oneshot import cli
from oneshot.services import publish


class RecordingAdapter:
    """Stands in for requests' transport so we can see the timeout that lands."""

    def __init__(self):
        self.seen = []

    def send(self, request, **kwargs):
        self.seen.append(kwargs.get("timeout"))
        import requests
        resp = requests.Response()
        resp.status_code = 200
        resp._content = b"{}"
        resp.url = request.url
        resp.request = request
        return resp

    def close(self):
        pass


def _session_with(adapter):
    session = publish.build_session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def test_session_applies_default_timeout_to_every_call():
    adapter = RecordingAdapter()
    session = _session_with(adapter)

    session.get("https://graph.instagram.com/v21.0/123")
    session.post("https://graph.instagram.com/v21.0/123/media")

    assert adapter.seen == [
        (publish.CONNECT_TIMEOUT, publish.READ_TIMEOUT),
        (publish.CONNECT_TIMEOUT, publish.READ_TIMEOUT),
    ]


def test_explicit_timeout_still_wins():
    adapter = RecordingAdapter()
    session = _session_with(adapter)

    session.post("https://uguu.se/upload", timeout=60)

    assert adapter.seen == [60]


def test_graph_calls_go_out_with_a_timeout():
    """The five Graph calls were the ones missing a ceiling."""
    adapter = RecordingAdapter()
    session = _session_with(adapter)
    cfg = SimpleNamespace(user_id="42", access_token="TOK")

    publish.InstagramPublisher(cfg, session)._permalink("999")

    assert adapter.seen and all(t is not None for t in adapter.seen)


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="needs SIGALRM")
def test_watchdog_interrupts_a_hanging_call():
    with pytest.raises(TimeoutError):
        with cli.watchdog(1):
            time.sleep(5)


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="needs SIGALRM")
def test_watchdog_clears_its_alarm_on_success():
    with cli.watchdog(30):
        pass
    assert signal.alarm(0) == 0


def test_schedule_has_retries_after_the_main_slot():
    slots = cli.schedule_entries(21)
    assert slots[0] == (21, 0)
    assert len(slots) > 1


def test_retries_never_cross_midnight():
    """drip_gate is per calendar day, so a post-midnight retry would double-post."""
    for hour in range(24):
        assert all(h == hour or h > hour for h, _ in cli.schedule_entries(hour))
        assert all(0 <= h <= 23 for h, _ in cli.schedule_entries(hour))
        assert all(h >= hour for h, _ in cli.schedule_entries(hour))


def test_rendered_schedule_is_valid_plist_xml():
    import plistlib

    template = (cli._repo_root() / "scripts" / "com.oneshot.drip.template.plist").read_text()
    text = (template
            .replace("__PYTHON__", "/usr/bin/python3")
            .replace("__REPO__", "/repo")
            .replace("__PHOTOS_DIR__", "/photos")
            .replace("__SCHEDULE__", cli.render_schedule(21))
            .replace("__HOUR__", "21"))

    parsed = plistlib.loads(text.encode())
    assert parsed["StartCalendarInterval"][0] == {"Hour": 21, "Minute": 0}
    assert len(parsed["StartCalendarInterval"]) == len(cli.schedule_entries(21))
    assert parsed["EnvironmentVariables"]["PYTHONUNBUFFERED"] == "1"


def _queued_folder(tmp_path):
    from datetime import datetime
    from oneshot.services import Queue
    from tests.conftest import make_jpeg

    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 24, 9, 0))
    Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9.0, "caption": "cap"}])
    # A scratch folder now names its own credentials and asks to publish. Neither
    # is read here because _publish is faked; the point is that the constraint is
    # satisfied the way a probe should satisfy it.
    return SimpleNamespace(folder=str(tmp_path), env=str(tmp_path / ".env"),
                           force=False, yes=True)


def test_post_next_reports_failure_instead_of_claiming_success(tmp_path, monkeypatch, capsys):
    from oneshot.services import PostedLog, Queue

    args = _queued_folder(tmp_path)
    notes = []

    def boom(*a, **kw):
        raise RuntimeError("could not publish via any host")

    monkeypatch.setattr(cli, "_publish", boom)
    monkeypatch.setattr(cli, "notify", lambda title, msg: notes.append((title, msg)))

    assert cli.cmd_post_next(args) == 1
    assert "FAILED" in capsys.readouterr().out
    assert notes and "A.JPG" in notes[0][1]

    # a failed publish must not consume the queue entry or fake a posted record
    assert PostedLog(tmp_path).load() == []
    assert Queue(tmp_path).next_unposted(set()).file == "A.JPG"
    assert (tmp_path / "queue" / "A.JPG").exists()


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="needs SIGALRM")
def test_post_next_gives_up_rather_than_hanging_forever(tmp_path, monkeypatch):
    """The original bug: this call never returned, so launchd skipped every
    later firing."""
    args = _queued_folder(tmp_path)
    monkeypatch.setattr(cli, "DRIP_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(cli, "notify", lambda *a: None)
    monkeypatch.setattr(cli, "_publish", lambda *a, **kw: time.sleep(30))

    started = time.monotonic()
    assert cli.cmd_post_next(args) == 1
    assert time.monotonic() - started < 10


def _log_post(tmp_path, when, winner="OLD.JPG"):
    from oneshot.services import PostedLog
    PostedLog(tmp_path).append({"winner": winner, "day": "2026-08-24",
                                "posted_at": when.isoformat()})


def test_gate_blocks_a_second_post_inside_the_spacing_window(tmp_path):
    """A 23:40 post and a 00:00 retry are different calendar days but 20 minutes
    apart — the spacing rule is what catches that."""
    from datetime import datetime, timedelta, timezone

    posted = datetime(2026, 8, 24, 23, 40, tzinfo=timezone.utc)
    _log_post(tmp_path, posted)

    ok, reason = cli.drip_gate(tmp_path, posted + timedelta(minutes=20))

    assert ok is False
    assert "0.3h ago" in reason


def test_gate_allows_the_next_day_once_the_window_has_passed(tmp_path):
    from datetime import datetime, timedelta, timezone

    _log_post(tmp_path, datetime(2026, 8, 24, 21, 0, tzinfo=timezone.utc))
    ok, reason = cli.drip_gate(tmp_path, datetime(2026, 8, 25, 21, 0, tzinfo=timezone.utc))

    assert ok is True, reason


def test_gate_spacing_matches_the_configured_window(tmp_path):
    from datetime import datetime, timedelta, timezone

    posted = datetime(2026, 8, 24, 20, 0, tzinfo=timezone.utc)
    _log_post(tmp_path, posted)
    window = timedelta(hours=cli.MIN_HOURS_BETWEEN_POSTS)

    assert cli.drip_gate(tmp_path, posted + window - timedelta(minutes=1))[0] is False
    assert cli.drip_gate(tmp_path, posted + window + timedelta(minutes=1))[0] is True


def test_force_still_overrides_the_spacing_rule(tmp_path):
    from datetime import datetime, timedelta, timezone

    posted = datetime(2026, 8, 24, 21, 0, tzinfo=timezone.utc)
    _log_post(tmp_path, posted)

    assert cli.drip_gate(tmp_path, posted + timedelta(minutes=5), force=True)[0] is True


def test_capture_day_falls_back_to_mtime_when_exif_is_stripped(tmp_path):
    """Edited exports lose EXIF; dating them to today buries them behind frames
    that were actually shot later."""
    import os
    from datetime import datetime
    from oneshot.services import library

    export = tmp_path / "edited.jpg"
    export.write_bytes(b"not really a jpeg")
    shot = datetime(2026, 8, 24, 19, 14).timestamp()
    os.utime(export, (shot, shot))

    assert library._capture_day(export) == "2026-08-24"


def test_capture_day_still_prefers_real_exif(tmp_path):
    from datetime import datetime
    from oneshot.services import library
    from tests.conftest import make_jpeg

    frame = make_jpeg(tmp_path / "F.JPG", capture=datetime(2026, 8, 22, 9, 0))

    assert library._capture_day(frame) == "2026-08-22"
