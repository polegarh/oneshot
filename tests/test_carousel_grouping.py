"""The grouping rule.

Two signals doing two jobs: `near_dupe_of` drops redundant frames of one moment,
and `set` gathers frames that share an idea into one carousel. They are not the
same thing, and the tests here are mostly about keeping them apart.
"""
from datetime import datetime

from oneshot.models import QueueEntry
from oneshot.services import PostedLog, Queue
from tests.conftest import make_jpeg


def _frames(tmp_path, *names, capture=datetime(2026, 8, 2, 9, 0)):
    for n in names:
        make_jpeg(tmp_path / n, capture=capture)


def test_a_themed_set_becomes_one_carousel(tmp_path):
    _frames(tmp_path, "HAT1.JPG", "HAT2.JPG", "HAT3.JPG")
    added = Queue(tmp_path).enqueue([
        {"file": "HAT1.JPG", "score": 8.9, "caption": "cowboy hats", "set": "hats",
         "carousel_caption": "Everyone came in costume. Nobody agreed on which century."},
        {"file": "HAT2.JPG", "score": 8.6, "caption": "feathered hat", "set": "hats"},
        {"file": "HAT3.JPG", "score": 8.4, "caption": "sausage cap", "set": "hats"},
    ])
    assert len(added) == 1
    e = added[0]
    assert e.is_carousel and e.files == ["HAT1.JPG", "HAT2.JPG", "HAT3.JPG"]
    assert e.post_caption.startswith("Everyone came in costume")


def test_set_order_is_the_rankers_order_not_the_score_order(tmp_path):
    """A sequence has to read in time. Only the ranker knows it is a sequence, so
    the order it listed the frames in is the order they post in."""
    _frames(tmp_path, "POSE.JPG", "DRINK.JPG")
    e = Queue(tmp_path).enqueue([
        {"file": "POSE.JPG", "score": 8.2, "caption": "holds up two steins", "set": "steins"},
        {"file": "DRINK.JPG", "score": 9.4, "caption": "drinks from both", "set": "steins"},
    ])[0]
    assert e.files == ["POSE.JPG", "DRINK.JPG"]     # not reordered by score
    assert e.file == "POSE.JPG"                     # first listed is the cover


def test_near_dupes_are_still_thinned_to_the_best_one(tmp_path):
    """The old behaviour, unchanged. Frames of one moment make a repetitive
    carousel, so they do not become one."""
    _frames(tmp_path, "KING.JPG", "KING2.JPG", "GROUP.JPG", "GROUP2.JPG")
    added = Queue(tmp_path).enqueue([
        {"file": "KING.JPG", "score": 9.0, "caption": "king"},
        {"file": "GROUP.JPG", "score": 8.7, "caption": "group"},
        {"file": "GROUP2.JPG", "score": 8.2, "caption": "looser", "near_dupe_of": "GROUP.JPG"},
        {"file": "KING2.JPG", "score": 8.1, "caption": "action",
         "flags": ["near_dupe_of:KING.JPG"]},
    ])
    assert {e.file for e in added} == {"KING.JPG", "GROUP.JPG"}
    assert all(not e.is_carousel for e in added)


def test_a_near_dupe_does_not_sneak_into_a_set(tmp_path):
    """A redundant frame is dropped even when it names a set, so a themed post
    cannot quietly fill up with four takes of the same shot."""
    _frames(tmp_path, "A.JPG", "A2.JPG", "B.JPG")
    e = Queue(tmp_path).enqueue([
        {"file": "A.JPG", "score": 9.0, "caption": "a", "set": "dog"},
        {"file": "A2.JPG", "score": 8.5, "caption": "same beat", "set": "dog",
         "near_dupe_of": "A.JPG"},
        {"file": "B.JPG", "score": 8.6, "caption": "b", "set": "dog"},
    ])[0]
    assert e.files == ["A.JPG", "B.JPG"]


def test_a_frame_with_no_set_is_a_single_post(tmp_path):
    _frames(tmp_path, "SOLO.JPG")
    e = Queue(tmp_path).enqueue([{"file": "SOLO.JPG", "score": 9, "caption": "solo"}])[0]
    assert not e.is_carousel and e.files == ["SOLO.JPG"]
    assert e.post_caption == "solo"


def test_a_set_of_one_is_a_single_post(tmp_path):
    _frames(tmp_path, "LONE.JPG")
    e = Queue(tmp_path).enqueue(
        [{"file": "LONE.JPG", "score": 9, "caption": "lone", "set": "hats"}])[0]
    assert not e.is_carousel


def test_single_post_manifest_shape_is_unchanged(tmp_path):
    """A single post must serialise exactly as it did before carousels existed."""
    _frames(tmp_path, "SOLO.JPG")
    Queue(tmp_path).enqueue([{"file": "SOLO.JPG", "score": 9, "caption": "solo"}])
    d = Queue(tmp_path).load()[0].to_dict()
    assert "files" not in d and "carousel_caption" not in d


def test_two_sets_are_two_posts(tmp_path):
    _frames(tmp_path, "H1.JPG", "H2.JPG", "D1.JPG", "D2.JPG")
    added = Queue(tmp_path).enqueue([
        {"file": "H1.JPG", "score": 9, "caption": "h1", "set": "hats"},
        {"file": "D1.JPG", "score": 8.9, "caption": "d1", "set": "dog"},
        {"file": "H2.JPG", "score": 8.8, "caption": "h2", "set": "hats"},
        {"file": "D2.JPG", "score": 8.7, "caption": "d2", "set": "dog"},
    ])
    assert len(added) == 2
    assert {tuple(e.files) for e in added} == {("H1.JPG", "H2.JPG"), ("D1.JPG", "D2.JPG")}


def test_a_set_is_capped_at_ten_frames(tmp_path):
    names = [f"F{i:02d}.JPG" for i in range(13)]
    _frames(tmp_path, *names)
    e = Queue(tmp_path).enqueue(
        [{"file": n, "score": 8.5, "caption": n, "set": "big"} for n in names])[0]
    assert len(e.files) == 10
    assert e.files == names[:10]


def test_every_frame_of_a_set_is_copied_into_the_queue(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    Queue(tmp_path).enqueue([
        {"file": "A.JPG", "score": 9, "caption": "a", "set": "s"},
        {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"},
    ])
    assert (tmp_path / "queue" / "A.JPG").exists()
    assert (tmp_path / "queue" / "B.JPG").exists()


def test_mark_posted_moves_every_frame_of_a_carousel(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    q = Queue(tmp_path)
    entry = q.enqueue([
        {"file": "A.JPG", "score": 9, "caption": "a", "set": "s"},
        {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"},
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
    q.enqueue([{"file": "A.JPG", "score": 9, "caption": "a", "set": "s"},
               {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"}])
    assert q.next_unposted({"B.JPG"}) is None


def test_a_frame_already_queued_is_not_queued_again(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    q = Queue(tmp_path)
    q.enqueue([{"file": "A.JPG", "score": 9, "caption": "a", "set": "s"},
               {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"}])
    assert q.enqueue([{"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"}]) == []


def test_dupe_of_an_already_posted_frame_is_dropped(tmp_path):
    _frames(tmp_path, "B.JPG")
    added = Queue(tmp_path).enqueue(
        [{"file": "B.JPG", "score": 8.4, "caption": "b", "near_dupe_of": "A.JPG"}],
        already_posted={"A.JPG"})
    assert added == []


def test_dupe_whose_keeper_is_absent_is_kept(tmp_path):
    _frames(tmp_path, "ONLY.JPG")
    added = Queue(tmp_path).enqueue(
        [{"file": "ONLY.JPG", "score": 8.3, "caption": "solo", "near_dupe_of": "GONE.JPG"}])
    assert {e.file for e in added} == {"ONLY.JPG"}


def test_entry_roundtrips_through_the_manifest(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    Queue(tmp_path).enqueue([
        {"file": "A.JPG", "score": 9, "caption": "a", "set": "s",
         "carousel_caption": "step right up"},
        {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"},
    ])
    e = Queue(tmp_path).load()[0]
    assert e.files == ["A.JPG", "B.JPG"]
    assert e.carousel_caption == "step right up"


def test_legacy_manifest_without_files_reads_as_a_single(tmp_path):
    e = QueueEntry.from_dict({"file": "OLD.JPG", "caption": "legacy"})
    assert e.files == ["OLD.JPG"] and not e.is_carousel


# --- near_dupe_of chains: link direction and score order must not decide the answer ---

def _chain(tmp_path, scores):
    """A <- B <- C, with whatever scores. Two posts of near-duplicates is exactly
    what this feature exists to prevent, so the answer must not depend on scores."""
    _frames(tmp_path, "A.JPG", "B.JPG", "C.JPG")
    return Queue(tmp_path).enqueue([
        {"file": "A.JPG", "score": scores[0], "caption": "a"},
        {"file": "B.JPG", "score": scores[1], "caption": "b", "near_dupe_of": "A.JPG"},
        {"file": "C.JPG", "score": scores[2], "caption": "c", "near_dupe_of": "B.JPG"},
    ])


def test_a_dupe_chain_collapses_to_one_post_scores_descending(tmp_path):
    added = _chain(tmp_path, (9.0, 8.5, 8.0))
    assert len(added) == 1 and added[0].file == "A.JPG"


def test_a_dupe_chain_collapses_to_one_post_scores_ascending(tmp_path):
    """The case that used to split into two posts of near-duplicates."""
    added = _chain(tmp_path, (8.0, 8.5, 9.0))
    assert len(added) == 1 and added[0].file == "C.JPG"


def test_a_dupe_cycle_does_not_hang_or_split(tmp_path):
    """Real batches contain these: two frames each flagged as the other's dupe."""
    _frames(tmp_path, "X.JPG", "Y.JPG")
    added = Queue(tmp_path).enqueue([
        {"file": "X.JPG", "score": 8.4, "caption": "x", "near_dupe_of": "Y.JPG"},
        {"file": "Y.JPG", "score": 8.6, "caption": "y", "near_dupe_of": "X.JPG"},
    ])
    assert len(added) == 1 and added[0].file == "Y.JPG"


def test_a_whole_chain_is_dropped_when_its_root_is_already_posted(tmp_path):
    _frames(tmp_path, "B.JPG", "C.JPG")
    added = Queue(tmp_path).enqueue([
        {"file": "B.JPG", "score": 8.5, "caption": "b", "near_dupe_of": "A.JPG"},
        {"file": "C.JPG", "score": 8.9, "caption": "c", "near_dupe_of": "B.JPG"},
    ], already_posted={"A.JPG"})
    assert added == []


# --- the 10-frame cap ---

def test_frames_cut_by_the_carousel_cap_are_named_not_mislabelled(tmp_path):
    """They were reported as 'already queued/posted, or a near-dupe of one' when
    none of them was — the one place the owner would look, telling them the
    opposite of what happened."""
    names = [f"F{i:02d}.JPG" for i in range(13)]
    _frames(tmp_path, *names)
    q = Queue(tmp_path)
    q.enqueue([{"file": n, "score": 8.9, "caption": n, "set": "big"} for n in names])
    assert q.overflow == names[10:]


def test_nothing_overflows_when_a_set_fits(tmp_path):
    _frames(tmp_path, "A.JPG", "B.JPG")
    q = Queue(tmp_path)
    q.enqueue([{"file": "A.JPG", "score": 9, "caption": "a", "set": "s"},
               {"file": "B.JPG", "score": 8.5, "caption": "b", "set": "s"}])
    assert q.overflow == []


def test_a_pin_decides_the_order_the_filename_otherwise_would(tmp_path):
    """Every frame from one shoot shares a capture_date, so the tie-break is the
    filename and a lowercase name sorts behind every uppercase one. That is the
    whole reason a pin exists: it is the only way to say "this one next"."""
    for n in ("DSCF1.JPG", "vail.jpg", "vail2.jpg"):
        make_jpeg(tmp_path / n, capture=datetime(2026, 9, 20))
    q = Queue(tmp_path)
    q.enqueue([{"file": n, "score": 9, "caption": n} for n in
               ("DSCF1.JPG", "vail.jpg", "vail2.jpg")])
    assert q.next_unposted(set()).file == "DSCF1.JPG"     # filename order, unpinned

    entries = q.load()
    by = {e.file: e for e in entries}
    by["vail.jpg"].pin, by["vail2.jpg"].pin = 1, 2
    q._write(entries)

    picked, posted = [], set()
    for _ in range(3):
        e = q.next_unposted(posted)
        picked.append(e.file)
        posted.add(e.file)
    assert picked == ["vail.jpg", "vail2.jpg", "DSCF1.JPG"], (
        "pins go first in pin order; everything unpinned keeps the order it had"
    )


def test_a_manifest_with_no_pin_round_trips_byte_identical(tmp_path):
    """The condition that makes this feature reviewable. A reorder that rewrites
    every unrelated line produces a diff nobody can check, and this is the claim
    that would be easiest to break by accident in three weeks — to_dict must emit
    `pin` only when one is set."""
    for n in ("A.JPG", "B.JPG"):
        make_jpeg(tmp_path / n, capture=datetime(2026, 9, 20))
    q = Queue(tmp_path)
    q.enqueue([{"file": "A.JPG", "score": 9, "caption": "a"},
               {"file": "B.JPG", "score": 8.5, "caption": "b"}])

    manifest = tmp_path / "queue" / "queue.json"
    before = manifest.read_bytes()
    assert b"pin" not in before

    q._write(q.load())                      # load and write back, changing nothing
    assert manifest.read_bytes() == before, "an unpinned manifest must not be rewritten"

    entries = q.load()
    entries[0].pin = 1
    q._write(entries)
    after = manifest.read_bytes()
    assert b'"pin": 1' in after
    assert q.load()[0].pin == 1             # and it survives the round trip
