"""The ringmaster caption: one paragraph, Instagram-legal, with an honest fallback."""
from oneshot.models import IG_CAPTION_MAX, QueueEntry, one_paragraph


def _entry(**kw):
    base = dict(file="A.JPG", caption="cover line", files=["A.JPG", "B.JPG"])
    return QueueEntry(**{**base, **kw})


def test_carousel_posts_the_ringmaster_caption_not_the_covers():
    e = _entry(carousel_caption="Four tries at one pigeon. The pigeon won three. Swipe.")
    assert e.post_caption.startswith("Four tries")


def test_carousel_without_a_ringmaster_caption_falls_back_to_the_cover():
    assert _entry().post_caption == "cover line"


def test_single_post_caption_is_the_frames_own_line():
    e = QueueEntry(file="A.JPG", caption="quiet street")
    assert e.post_caption == "quiet street"


def test_ringmaster_caption_is_collapsed_to_one_paragraph():
    e = _entry(carousel_caption="Step right up.\n\nThree acts,\n  one pigeon.")
    assert e.post_caption == "Step right up. Three acts, one pigeon."


def test_caption_is_clamped_to_instagrams_limit():
    out = _entry(carousel_caption="x " * 3000).post_caption
    assert len(out) <= IG_CAPTION_MAX
    assert out.endswith("…")


def test_a_caption_that_fits_is_left_alone():
    text = "Two sentences. Both silly."
    assert one_paragraph(text) == text
