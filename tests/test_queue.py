import json
from datetime import datetime

import pytest

from oneshot import cli, postqueue
from tests.conftest import make_jpeg


# --------------------------------------------------------------------- enqueue

def test_enqueue_copies_files_and_records_manifest(tmp_path):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2, 9, 0))
    added = postqueue.enqueue(tmp_path, [{"file": "A.JPG", "score": 8.5, "caption": "cap A"}])

    assert len(added) == 1
    assert (tmp_path / "queue" / "A.JPG").exists()          # full-res copied in
    rec = postqueue.load_queue(tmp_path)[0]
    assert rec["file"] == "A.JPG"
    assert rec["caption"] == "cap A"
    assert rec["capture_date"] == "2026-08-02"


def test_enqueue_is_idempotent_on_duplicates(tmp_path):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 2))
    postqueue.enqueue(tmp_path, [{"file": "A.JPG", "score": 9, "caption": "cap"}])
    again = postqueue.enqueue(tmp_path, [{"file": "A.JPG", "score": 9, "caption": "cap"}])
    assert again == []                                       # nothing added second time
    assert len(postqueue.load_queue(tmp_path)) == 1


def test_enqueue_missing_file_errors(tmp_path):
    with pytest.raises(SystemExit, match="cannot queue missing file"):
        postqueue.enqueue(tmp_path, [{"file": "GHOST.JPG", "caption": "x"}])


def test_enqueue_suppresses_near_dupes_keeping_the_best(tmp_path):
    # the real July-25 shape: two moments, each with a near-dupe burstmate
    for name in ("KING.JPG", "KING2.JPG", "GROUP.JPG", "GROUP2.JPG"):
        make_jpeg(tmp_path / name, capture=datetime(2026, 7, 25))
    added = postqueue.enqueue(tmp_path, [
        {"file": "KING.JPG", "score": 9.0, "caption": "king"},
        {"file": "GROUP.JPG", "score": 8.7, "caption": "group"},
        {"file": "GROUP2.JPG", "score": 8.2, "caption": "group looser", "near_dupe_of": "GROUP.JPG"},
        {"file": "KING2.JPG", "score": 8.1, "caption": "king action",
         "flags": ["near_dupe_of:KING.JPG"]},            # flags form also honored
    ])
    queued = {r["file"] for r in added}
    assert queued == {"KING.JPG", "GROUP.JPG"}            # both dupes suppressed


def test_enqueue_suppresses_dupe_of_already_posted_frame(tmp_path):
    make_jpeg(tmp_path / "KING2.JPG", capture=datetime(2026, 7, 25))
    added = postqueue.enqueue(
        tmp_path,
        [{"file": "KING2.JPG", "score": 8.1, "caption": "dupe", "near_dupe_of": "KING.JPG"}],
        already_posted={"KING.JPG"},                     # keeper already went out
    )
    assert added == []


def test_enqueue_keeps_dupe_when_its_keeper_is_absent(tmp_path):
    # near_dupe_of points at a frame that never made the queue -> the dupe stands
    make_jpeg(tmp_path / "ONLY.JPG", capture=datetime(2026, 7, 25))
    added = postqueue.enqueue(
        tmp_path,
        [{"file": "ONLY.JPG", "score": 8.3, "caption": "solo", "near_dupe_of": "GONE.JPG"}],
    )
    assert {r["file"] for r in added} == {"ONLY.JPG"}


# ----------------------------------------------------------------- next_unposted

def test_next_unposted_is_oldest_by_capture_date(tmp_path):
    make_jpeg(tmp_path / "NEW.JPG", capture=datetime(2026, 8, 2))
    make_jpeg(tmp_path / "OLD.JPG", capture=datetime(2026, 7, 25))
    postqueue.enqueue(tmp_path, [
        {"file": "NEW.JPG", "score": 9, "caption": "new"},
        {"file": "OLD.JPG", "score": 9, "caption": "old"},
    ])
    assert postqueue.next_unposted(tmp_path, set())["file"] == "OLD.JPG"


def test_next_unposted_skips_already_posted(tmp_path):
    make_jpeg(tmp_path / "OLD.JPG", capture=datetime(2026, 7, 25))
    make_jpeg(tmp_path / "NEW.JPG", capture=datetime(2026, 8, 2))
    postqueue.enqueue(tmp_path, [
        {"file": "OLD.JPG", "score": 9, "caption": "old"},
        {"file": "NEW.JPG", "score": 9, "caption": "new"},
    ])
    # OLD already posted -> next should be NEW
    assert postqueue.next_unposted(tmp_path, {"OLD.JPG"})["file"] == "NEW.JPG"


def test_next_unposted_empty_returns_none(tmp_path):
    assert postqueue.next_unposted(tmp_path, set()) is None


def test_mark_posted_moves_file_and_drops_from_manifest(tmp_path):
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 9))
    make_jpeg(tmp_path / "B.JPG", capture=datetime(2026, 8, 9))
    postqueue.enqueue(tmp_path, [
        {"file": "A.JPG", "score": 9, "caption": "a"},
        {"file": "B.JPG", "score": 9, "caption": "b"},
    ])
    postqueue.mark_posted(tmp_path, "A.JPG")

    assert [e["file"] for e in postqueue.load_queue(tmp_path)] == ["B.JPG"]   # dropped
    assert not (tmp_path / "queue" / "A.JPG").exists()                        # left queue/
    assert (tmp_path / "posted" / "A.JPG").exists()                          # landed in posted/


def test_mark_posted_survives_missing_file(tmp_path):
    # defensive: dropping from the manifest still works even if the file is gone
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 9))
    postqueue.enqueue(tmp_path, [{"file": "A.JPG", "score": 9, "caption": "a"}])
    (tmp_path / "queue" / "A.JPG").unlink()
    postqueue.mark_posted(tmp_path, "A.JPG")
    assert postqueue.load_queue(tmp_path) == []


def test_queue_cannot_repost_after_mark_posted_even_without_log(tmp_path):
    # the whole point: a lost posted-log can't cause a re-post, because the
    # posted frame is no longer in the queue at all
    make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 8, 9))
    postqueue.enqueue(tmp_path, [{"file": "A.JPG", "score": 9, "caption": "a"}])
    postqueue.mark_posted(tmp_path, "A.JPG")
    assert postqueue.next_unposted(tmp_path, set()) is None   # empty log, still nothing to post


# --------------------------------------------------------------------- cli glue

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
    queued = {e["file"] for e in postqueue.load_queue(tmp_path)}
    assert queued == {"GOOD.JPG"}                            # MEH filtered out


def _at(y, mo, d, h, mi=0):
    """A tz-aware local datetime, however the test machine is configured."""
    return datetime(y, mo, d, h, mi).astimezone()


def test_drip_gate_allows_evening_post(tmp_path):
    ok, _ = cli.drip_gate(tmp_path, _at(2026, 8, 6, 21, 0))
    assert ok is True


def test_drip_gate_allows_morning_catchup(tmp_path):
    # a MacBook asleep at 21:00 fires the missed job on the morning wake — it must
    # POST, not skip (the old evening-only gate caused missed days)
    ok, _ = cli.drip_gate(tmp_path, _at(2026, 8, 6, 10, 0))
    assert ok is True


def test_drip_gate_blocks_second_post_same_day(tmp_path):
    cli.append_posted(tmp_path, {"winner": "A.JPG",
                                 "posted_at": _at(2026, 8, 6, 10, 0).isoformat()})
    # the morning catch-up already posted today, so the 21:00 scheduled run holds
    ok, reason = cli.drip_gate(tmp_path, _at(2026, 8, 6, 21, 0))
    assert ok is False and "already posted today" in reason


def test_drip_gate_allows_next_day_after_a_post(tmp_path):
    cli.append_posted(tmp_path, {"winner": "A.JPG",
                                 "posted_at": _at(2026, 8, 6, 21, 0).isoformat()})
    ok, _ = cli.drip_gate(tmp_path, _at(2026, 8, 7, 21, 0))     # next evening
    assert ok is True


def test_drip_gate_force_bypasses_both_guards(tmp_path):
    cli.append_posted(tmp_path, {"winner": "A.JPG",
                                 "posted_at": _at(2026, 8, 6, 21, 0).isoformat()})
    ok, _ = cli.drip_gate(tmp_path, _at(2026, 8, 6, 10, 0), force=True)  # morning + already posted
    assert ok is True


def test_cmd_post_next_skips_when_queue_empty(tmp_path, capsys):
    # empty queue must return cleanly WITHOUT touching the network / creds.
    # --force bypasses the time-of-day gate so the test doesn't depend on the clock.
    assert cli.main(["post-next", str(tmp_path), "--force"]) == 0
    assert "nothing to post" in capsys.readouterr().out.lower()


def test_cmd_post_next_selects_next_unposted_across_days(tmp_path):
    # a prior drip post must not block the next queued photo
    make_jpeg(tmp_path / "OLD.JPG", capture=datetime(2026, 7, 25))
    postqueue.enqueue(tmp_path, [{"file": "OLD.JPG", "score": 9, "caption": "old"}])
    cli.append_posted(tmp_path, {"day": "2026-07-25", "winner": "OLD.JPG", "media_id": "M1"})

    make_jpeg(tmp_path / "NEW.JPG", capture=datetime(2026, 8, 2))
    postqueue.enqueue(tmp_path, [{"file": "NEW.JPG", "score": 9, "caption": "new"}])

    # OLD is posted; the next drip should select NEW and get PAST the guards
    # (--force skips the clock gate), failing only at the network step (no creds).
    with pytest.raises(SystemExit) as exc:
        cli.main(["post-next", str(tmp_path), "--force", "--env", "/nonexistent.env"])
    assert "Instagram config" in str(exc.value)             # reached publish, not blocked
