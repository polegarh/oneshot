import json
from datetime import datetime

import pytest

from oneshot import cli
from oneshot.prep import frames_for_day, prep
from tests.conftest import make_jpeg


def test_prep_writes_thumbs_and_manifest(tmp_path):
    make_jpeg(tmp_path / "DSCF01.JPG", size=(4000, 3000))
    make_jpeg(tmp_path / "DSCF02.JPG", size=(4000, 3000))
    manifest = prep(tmp_path)

    thumbs = tmp_path / ".thumbs"
    assert manifest["count"] == 2
    assert (thumbs / "DSCF01.JPG").exists()
    assert (thumbs / "manifest.json").exists()
    data = json.loads((thumbs / "manifest.json").read_text())
    assert {f["file"] for f in data["frames"]} == {"DSCF01.JPG", "DSCF02.JPG"}


def test_prep_empty_folder_errors(tmp_path):
    with pytest.raises(SystemExit, match="no JPEGs"):
        prep(tmp_path)


def test_prep_day_scopes_to_one_capture_date(tmp_path):
    make_jpeg(tmp_path / "OLD1.JPG", capture=datetime(2026, 7, 12, 14, 0))
    make_jpeg(tmp_path / "NEW1.JPG", capture=datetime(2026, 7, 25, 10, 0))
    make_jpeg(tmp_path / "NEW2.JPG", capture=datetime(2026, 7, 25, 12, 0))

    manifest = prep(tmp_path, day="2026-07-25")
    assert manifest["count"] == 2
    assert {f["file"] for f in manifest["frames"]} == {"NEW1.JPG", "NEW2.JPG"}


def test_prep_day_latest_picks_most_recent(tmp_path):
    make_jpeg(tmp_path / "OLD1.JPG", capture=datetime(2026, 7, 12, 14, 0))
    make_jpeg(tmp_path / "NEW1.JPG", capture=datetime(2026, 7, 25, 10, 0))
    manifest = prep(tmp_path, day="latest")
    assert {f["file"] for f in manifest["frames"]} == {"NEW1.JPG"}


def test_prep_day_with_no_matching_frames_errors(tmp_path):
    make_jpeg(tmp_path / "OLD1.JPG", capture=datetime(2026, 7, 12, 14, 0))
    with pytest.raises(SystemExit, match="for day '2026-07-25'"):
        prep(tmp_path, day="2026-07-25")


def test_frames_for_day_none_keeps_all(tmp_path):
    a = make_jpeg(tmp_path / "A.JPG", capture=datetime(2026, 7, 25))
    b = make_jpeg(tmp_path / "B.JPG")  # no EXIF
    assert frames_for_day([a, b], None) == [a, b]


def test_posted_log_is_append_only_and_day_keyed(tmp_path):
    assert cli.load_posted(tmp_path) == []
    assert cli.posted_for_day(tmp_path, "2026-07-12") is None

    cli.append_posted(tmp_path, {"day": "2026-07-12", "media_id": "M1"})
    cli.append_posted(tmp_path, {"day": "2026-07-25", "media_id": "M2"})

    log = cli.load_posted(tmp_path)
    assert [r["media_id"] for r in log] == ["M1", "M2"]
    assert cli.posted_for_day(tmp_path, "2026-07-12")["media_id"] == "M1"
    assert cli.posted_for_day(tmp_path, "2026-07-25")["media_id"] == "M2"


def test_load_posted_tolerates_legacy_single_dict(tmp_path):
    # old format was a single record, not a list
    cli._posted_path(tmp_path).write_text(json.dumps({"day": "2026-07-12", "media_id": "M1"}))
    log = cli.load_posted(tmp_path)
    assert log == [{"day": "2026-07-12", "media_id": "M1"}]


def test_folder_defaults_to_oneshot_photos():
    # lives outside the TCC-protected Desktop so sandboxed/scheduled runs can read it
    parser = cli.build_parser()
    assert cli.DEFAULT_FOLDER == "~/oneshot-photos"
    for sub in ("prep", "post"):
        assert parser.parse_args([sub]).folder == "~/oneshot-photos"


def test_folder_still_accepts_explicit_arg():
    parser = cli.build_parser()
    assert parser.parse_args(["prep", "/some/dir"]).folder == "/some/dir"


def test_detail_writes_full_and_crop(tmp_path):
    make_jpeg(tmp_path / "DSCF01.JPG", size=(6000, 4000))
    make_jpeg(tmp_path / "DSCF02.JPG", size=(6000, 4000))
    assert cli.main(["detail", str(tmp_path), "DSCF01.JPG", "DSCF02.JPG"]) == 0
    d = tmp_path / ".detail"
    assert (d / "DSCF01.JPG").exists()
    assert (d / "DSCF01.crop.jpg").exists()
    assert (d / "DSCF02.crop.jpg").exists()


def test_detail_missing_file_errors(tmp_path):
    with pytest.raises(SystemExit, match="file not found"):
        cli.main(["detail", str(tmp_path), "nope.JPG"])


def test_post_refuses_without_verdict(tmp_path):
    make_jpeg(tmp_path / "DSCF01.JPG")
    with pytest.raises(SystemExit, match="no verdict"):
        cli.main(["post", str(tmp_path)])


def test_post_blocks_when_same_day_already_posted(tmp_path):
    make_jpeg(tmp_path / "DSCF01.JPG", capture=datetime(2026, 7, 25, 10, 0))
    (tmp_path / "verdict.json").write_text(
        json.dumps({"winner": "DSCF01.JPG", "caption": "x"})
    )
    cli.append_posted(tmp_path, {"day": "2026-07-25", "winner": "DSCF01.JPG", "media_id": "M1"})
    with pytest.raises(SystemExit, match="already posted the 2026-07-25"):
        cli.main(["post", str(tmp_path)])


def test_post_not_blocked_by_a_different_days_post(tmp_path):
    # the whole point of the day-keyed log: yesterday's post must not block today.
    # A prior 2026-07-12 post in the same rolling-inbox folder should NOT stop a
    # 2026-07-25 winner. We assert it gets PAST the guard (failing later, at the
    # network step, since there are no real IG creds here).
    make_jpeg(tmp_path / "NEW.JPG", capture=datetime(2026, 7, 25, 10, 0))
    (tmp_path / "verdict.json").write_text(
        json.dumps({"winner": "NEW.JPG", "caption": "x"})
    )
    cli.append_posted(tmp_path, {"day": "2026-07-12", "winner": "OLD.JPG", "media_id": "M1"})
    with pytest.raises(SystemExit) as exc:
        cli.main(["post", str(tmp_path), "--yes", "--env", "/nonexistent.env"])
    # got past the day guard: the error is the missing IG config, not "already posted"
    assert "already posted" not in str(exc.value)
    assert "Instagram config" in str(exc.value)
