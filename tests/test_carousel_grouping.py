"""The grouping rule: near-dupes used to be thrown away, now they become one post."""
from datetime import datetime

from oneshot.models import QueueEntry
from oneshot.services import PostedLog, Queue
from tests.conftest import make_jpeg


def _frames(tmp_path, *names, capture=datetime(2026, 8, 2, 9, 0)):
    for n in names:
        make_jpeg(tmp_path / n, capture=capture)


def test_cluster_becomes_one_carousel_post_best_frame_first(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG", "C.JPG")
    added = Queue(tmp_path).enqueue([
        {"file": "B.JPG", "score": 8.2, "caption": "b", "near_dupe_of": "A.JPG"},
        {"file": "A.JPG", "score": 9.1, "caption": "a", "carousel_caption": "roll up"},
        {"file": "C.JPG", "score": 8.7, "caption": "c", "flags": ["near_dupe_of:A.JPG"]},
    ])
    assert len(added) == 1
    e = added[0]
    assert e.is_carousel
    assert e.file == "A.JPG"                       # cover is the highest score
    assert e.files == ["A.JPG", "C.JPG", "B.JPG"]  # the rest follow by score
    assert e.post_caption == "roll up"


def test_a_cluster_of_one_is_still_a_single_post(tmp_path):
    _frames(tmp_path, "SOLO.JPG")
    e = Queue(tmp_path).enqueue([{"file": "SOLO.JPG", "score": 9, "caption": "solo"}])[0]
    assert not e.is_carousel
    assert e.files == ["SOLO.JPG"]
    assert e.post_caption == "solo"


def test_single_post_manifest_shape_is_unchanged(tmp_path):
    """A group of one must serialise exactly as it did before carousels existed."""
    _frames(tmp_path, "SOLO.JPG")
    Queue(tmp_path).enqueue([{"file": "SOLO.JPG", "score": 9, "caption": "solo"}])
    d = Queue(tmp_path).load()[0].to_dict()
    assert "files" not in d and "carousel_caption" not in d


def test_carousel_is_capped_at_ten_frames_by_score(tmp_path):
    names = [f"F{i:02d}.JPG" for i in range(13)]
    _frames(tmp_path, *names)
    items = [{"file": "F00.JPG", "score": 9.9, "caption": "cover"}]
    items += [{"file": n, "score": 8.0 + i / 100, "caption": n, "near_dupe_of": "F00.JPG"}
              for i, n in enumerate(names[1:])]
    e = Queue(tmp_path).enqueue(items)[0]
    assert len(e.files) == 10
    assert e.files[0] == "F00.JPG"
    assert "F01.JPG" not in e.files          # lowest-scoring members are the ones dropped


def test_unrelated_frames_stay_separate_posts(tmp_path):
    _frames(tmp_path, "X.JPG", "Y.JPG")
    added = Queue(tmp_path).enqueue([
        {"file": "X.JPG", "score": 9, "caption": "x"},
        {"file": "Y.JPG", "score": 8.5, "caption": "y"},
    ])
    assert len(added) == 2
    assert all(not e.is_carousel for e in added)


def test_cluster_whose_keeper_is_already_posted_is_dropped_whole(tmp_path):
    _frames(tmp_path, "B.JPG", "C.JPG")
    added = Queue(tmp_path).enqueue(
        [{"file": "B.JPG", "score": 8.4, "caption": "b", "near_dupe_of": "A.JPG"},
         {"file": "C.JPG", "score": 8.2, "caption": "c", "near_dupe_of": "A.JPG"}],
        already_posted={"A.JPG"},
    )
    assert added == []


def test_frame_already_in_a_queued_carousel_is_not_queued_again(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    q = Queue(tmp_path)
    q.enqueue([{"file": "A.JPG", "score": 9, "caption": "a"},
               {"file": "B.JPG", "score": 8.5, "caption": "b", "near_dupe_of": "A.JPG"}])
    again = q.enqueue([{"file": "B.JPG", "score": 8.5, "caption": "b", "near_dupe_of": "A.JPG"}])
    assert again == []


def test_every_carousel_frame_is_copied_into_the_queue(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    Queue(tmp_path).enqueue([
        {"file": "A.JPG", "score": 9, "caption": "a"},
        {"file": "B.JPG", "score": 8.5, "caption": "b", "near_dupe_of": "A.JPG"},
    ])
    assert (tmp_path / "queue" / "A.JPG").exists()
    assert (tmp_path / "queue" / "B.JPG").exists()


def test_mark_posted_moves_every_frame_of_a_carousel(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    q = Queue(tmp_path)
    entry = q.enqueue([
        {"file": "A.JPG", "score": 9, "caption": "a"},
        {"file": "B.JPG", "score": 8.5, "caption": "b", "near_dupe_of": "A.JPG"},
    ])[0]
    q.mark_posted(entry)
    assert q.load() == []
    for n in ("A.JPG", "B.JPG"):
        assert not (tmp_path / "queue" / n).exists()
        assert (tmp_path / "posted" / n).exists()


def test_posted_log_counts_every_frame_of_a_carousel_as_published(tmp_path):
    log = PostedLog(tmp_path)
    log.append({"winner": "A.JPG", "files": ["A.JPG", "B.JPG"], "media_id": "M1"})
    assert log.winners() == {"A.JPG", "B.JPG"}


def test_a_carousel_is_not_reposted_when_only_a_member_is_logged(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    q = Queue(tmp_path)
    q.enqueue([{"file": "A.JPG", "score": 9, "caption": "a"},
               {"file": "B.JPG", "score": 8.5, "caption": "b", "near_dupe_of": "A.JPG"}])
    assert q.next_unposted({"B.JPG"}) is None


def test_entry_roundtrips_through_the_manifest(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    Queue(tmp_path).enqueue([
        {"file": "A.JPG", "score": 9, "caption": "a", "carousel_caption": "step right up"},
        {"file": "B.JPG", "score": 8.5, "caption": "b", "near_dupe_of": "A.JPG"},
    ])
    e = Queue(tmp_path).load()[0]
    assert e.files == ["A.JPG", "B.JPG"]
    assert e.carousel_caption == "step right up"


def test_legacy_manifest_without_files_reads_as_a_single(tmp_path):
    e = QueueEntry.from_dict({"file": "OLD.JPG", "caption": "legacy"})
    assert e.files == ["OLD.JPG"] and not e.is_carousel
