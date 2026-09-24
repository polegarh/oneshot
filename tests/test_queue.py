import json
from datetime import datetime

import pytest

from oneshot import cli
from oneshot.services import PostedLog, Queue
from tests.conftest import make_jpeg


def test_enqueue_copies_files_and_records_manifest(tmp_path):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2, 9, 0))
    added = Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 8.5, "caption": "cap A"}])

    assert len(added) == 1
    assert (tmp_path / "queue" / "A.JPG").exists()
    e = Queue(tmp_path).load()[0]
    assert e.file == "A.JPG"
    assert e.caption == "cap A"
    assert e.capture_date == "2026-08-02"


def test_enqueue_is_idempotent_on_duplicates(tmp_path):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9, "caption": "cap"}])
    again = Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9, "caption": "cap"}])
    assert again == []
    assert len(Queue(tmp_path).load()) == 1


def test_enqueue_missing_file_errors(tmp_path):
    with pytest.raises(SystemExit, match="cannot queue missing file"):
        Queue(tmp_path).enqueue([{"file": "GHOST.JPG", "caption": "x"}])


def test_enqueue_suppresses_near_dupes_keeping_the_best(tmp_path):
    for name in ("KING.JPG", "KING2.JPG", "GROUP.JPG", "GROUP2.JPG"):
        make_jpeg(tmp_path / name, capture=datetime(2026, 7, 25))
    added = Queue(tmp_path).enqueue([
        {"file": "KING.JPG", "score": 9.0, "caption": "king"},
        {"file": "GROUP.JPG", "score": 8.7, "caption": "group"},
        {"file": "GROUP2.JPG", "score": 8.2, "caption": "group looser", "near_dupe_of": "GROUP.JPG"},
        {"file": "KING2.JPG", "score": 8.1, "caption": "king action",
         "flags": ["near_dupe_of:KING.JPG"]},
    ])
    assert {e.file for e in added} == {"KING.JPG", "GROUP.JPG"}


def test_enqueue_suppresses_dupe_of_already_posted_frame(tmp_path):
    make_jpeg(tmp_path / "KING2.JPG", capture=datetime(2026, 7, 25))
    added = Queue(tmp_path).enqueue(
        [{"file": "KING2.JPG", "score": 8.1, "caption": "dupe", "near_dupe_of": "KING.JPG"}],
        already_posted={"KING.JPG"},
    )
    assert added == []


def test_enqueue_keeps_dupe_when_its_keeper_is_absent(tmp_path):
    make_jpeg(tmp_path / "ONLY.JPG", capture=datetime(2026, 7, 25))
    added = Queue(tmp_path).enqueue(
        [{"file": "ONLY.JPG", "score": 8.3, "caption": "solo", "near_dupe_of": "GONE.JPG"}],
    )
    assert {e.file for e in added} == {"ONLY.JPG"}


def test_next_unposted_is_oldest_by_capture_date(tmp_path):
    make_jpeg(tmp_path / "NEW.JPG", capture=datetime(2026, 8, 2))
    make_jpeg(tmp_path / "OLD.JPG", capture=datetime(2026, 7, 25))
    Queue(tmp_path).enqueue([
        {"file": "NEW.JPG", "score": 9, "caption": "new"},
        {"file": "OLD.JPG", "score": 9, "caption": "old"},
    ])
    assert Queue(tmp_path).next_unposted(set()).file == "OLD.JPG"


def test_next_unposted_skips_already_posted(tmp_path):
    make_jpeg(tmp_path / "OLD.JPG", capture=datetime(2026, 7, 25))
    make_jpeg(tmp_path / "NEW.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([
        {"file": "OLD.JPG", "score": 9, "caption": "old"},
        {"file": "NEW.JPG", "score": 9, "caption": "new"},
    ])
    assert Queue(tmp_path).next_unposted({"OLD.JPG"}).file == "NEW.JPG"


def test_next_unposted_empty_returns_none(tmp_path):
    assert Queue(tmp_path).next_unposted(set()) is None


def test_mark_posted_moves_file_and_drops_from_manifest(tmp_path):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 9))
    make_jpeg(tmp_path / "B.JPG", capture=datetime(2026, 8, 9))
    q = Queue(tmp_path)
    q.enqueue([{"file": "A.JPG", "score": 9, "caption": "a"},
               {"file": "B.JPG", "score": 9, "caption": "b"}])
    q.mark_posted("A.JPG")

    assert [e.file for e in q.load()] == ["B.JPG"]
    assert not (tmp_path / "queue" / "A.JPG").exists()
    assert (tmp_path / "posted" / "A.JPG").exists()


def test_mark_posted_survives_missing_file(tmp_path):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 9))
    q = Queue(tmp_path)
    q.enqueue([{"file": "A.JPG", "score": 9, "caption": "a"}])
    (tmp_path / "queue" / "A.JPG").unlink()
    q.mark_posted("A.JPG")
    assert q.load() == []


def test_queue_cannot_repost_after_mark_posted_even_without_log(tmp_path):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 9))
    q = Queue(tmp_path)
    q.enqueue([{"file": "A.JPG", "score": 9, "caption": "a"}])
    q.mark_posted("A.JPG")
    assert q.next_unposted(set()) is None


def _write_verdict(folder, queue):
    (folder / "verdict.json").write_text(json.dumps({
        "winner": queue[0]["file"], "caption": queue[0]["caption"], "queue": queue,
    }))


def test_cmd_enqueue_only_takes_8_plus_with_captions(tmp_path):
    make_jpeg(tmp_path / "GOOD.JPG", capture=datetime(2026, 8, 2))
    make_jpeg(tmp_path / "MEH.JPG", capture=datetime(2026, 8, 2))
    _write_verdict(tmp_path, [
        {"file": "GOOD.JPG", "score": 8.4, "caption": "sharp and funny"},
        {"file": "MEH.JPG", "score": 6.9, "caption": "not good enough"},
    ])
    assert cli.main(["enqueue", str(tmp_path)]) == 0
    assert {e.file for e in Queue(tmp_path).load()} == {"GOOD.JPG"}


def _at(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi).astimezone()


def test_drip_gate_allows_evening_post(tmp_path):
    assert cli.drip_gate(tmp_path, _at(2026, 8, 6, 21, 0))[0] is True


def test_drip_gate_allows_morning_catchup(tmp_path):
    assert cli.drip_gate(tmp_path, _at(2026, 8, 6, 10, 0))[0] is True


def test_drip_gate_blocks_second_post_same_day(tmp_path):
    PostedLog(tmp_path).append({"winner": "A.JPG", "posted_at": _at(2026, 8, 6, 10, 0).isoformat()})
    ok, reason = cli.drip_gate(tmp_path, _at(2026, 8, 6, 21, 0))
    assert ok is False and "already posted today" in reason


def test_drip_gate_allows_next_day_after_a_post(tmp_path):
    PostedLog(tmp_path).append({"winner": "A.JPG", "posted_at": _at(2026, 8, 6, 21, 0).isoformat()})
    assert cli.drip_gate(tmp_path, _at(2026, 8, 7, 21, 0))[0] is True


def test_drip_gate_force_bypasses_the_guard(tmp_path):
    PostedLog(tmp_path).append({"winner": "A.JPG", "posted_at": _at(2026, 8, 6, 21, 0).isoformat()})
    assert cli.drip_gate(tmp_path, _at(2026, 8, 6, 10, 0), force=True)[0] is True


def test_cmd_post_next_skips_when_queue_empty(tmp_path, capsys):
    assert cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env"), "--yes"]) == 0
    assert "nothing to post" in capsys.readouterr().out.lower()


def test_cmd_post_next_selects_next_unposted_across_days(tmp_path):
    make_jpeg(tmp_path / "OLD.JPG", capture=datetime(2026, 7, 25))
    Queue(tmp_path).enqueue([{"file": "OLD.JPG", "score": 9, "caption": "old"}])
    PostedLog(tmp_path).append({"day": "2026-07-25", "winner": "OLD.JPG", "media_id": "M1"})

    make_jpeg(tmp_path / "NEW.JPG", capture=datetime(2026, 8, 2))
    Queue(tmp_path).enqueue([{"file": "NEW.JPG", "score": 9, "caption": "new"}])

    with pytest.raises(SystemExit) as exc:
        cli.main(["post-next", str(tmp_path), "--force", "--env", "/nonexistent.env", "--yes"])
    assert "Instagram config" in str(exc.value)
