"""The shared canvas. Instagram crops every carousel item to the first item's
aspect, so every item has to leave here already wearing that shape."""
import io

from PIL import Image

from oneshot.services.images import IG_MAX_ASPECT, IG_MIN_ASPECT, ImageService
from tests.conftest import make_jpeg


def _size(data: bytes) -> tuple[int, int]:
    return Image.open(io.BytesIO(data)).size


def _aspect(data: bytes) -> float:
    w, h = _size(data)
    return w / h


def _margins(data: bytes) -> tuple[int, int, int, int]:
    """Top, bottom, left, right white margin around the photo, in pixels."""
    img = Image.open(io.BytesIO(data))
    W, H = img.size
    l, t, r, b = img.convert("L").point(lambda px: 255 if px < 215 else 0).getbbox()
    return (t, H - b, l, W - r)


def test_group_render_gives_every_frame_one_shared_shape(tmp_path):
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000))
    port = make_jpeg(tmp_path / "PORT.JPG", size=(3000, 4000))
    square = make_jpeg(tmp_path / "SQ.JPG", size=(3000, 3000))

    out = ImageService().for_instagram_group([land, port, square])

    assert len({_size(o) for o in out}) == 1      # one shape, so Meta's crop does nothing


def test_the_canvas_does_not_depend_on_which_frame_comes_first(tmp_path):
    """No frame wins. Reordering a mixed group must not change its shape, because
    there is no non-arbitrary way to let a landscape or a portrait decide it."""
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000))
    port = make_jpeg(tmp_path / "PORT.JPG", size=(3000, 4000))
    svc = ImageService()
    assert _size(svc.for_instagram_group([land, port])[0]) == \
           _size(svc.for_instagram_group([port, land])[0])


def test_mixed_orientations_get_the_same_area_each(tmp_path):
    """Equal area is what stops one orientation reading as the big one."""
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000), color=(0, 0, 0))
    port = make_jpeg(tmp_path / "PORT.JPG", size=(3000, 4000), color=(0, 0, 0))
    areas = []
    for data in ImageService().for_instagram_group([land, port]):
        w, h = _photo_box(data)
        areas.append(w * h)
    assert abs(areas[0] - areas[1]) / max(areas) < 0.02


def test_a_uniform_shape_group_is_never_letterboxed(tmp_path):
    """Padding is only the price of mixing shapes. Frames that already share a
    shape sit on a canvas of that same shape, so only the mat separates them from
    the single posts they replace."""
    a = make_jpeg(tmp_path / "A.JPG", size=(4000, 3000), color=(10, 10, 10))
    b = make_jpeg(tmp_path / "B.JPG", size=(6000, 4500), color=(10, 10, 10))
    svc = ImageService()
    out = svc.for_instagram_group([a, b])
    assert _size(out[0]) == _size(out[1])
    for data in out:                       # equal on all four sides = nothing letterboxed
        m = _margins(data)
        assert max(m) - min(m) <= 1


def test_a_group_of_one_is_never_letterboxed(tmp_path):
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000), color=(10, 10, 10))
    m = _margins(ImageService().for_instagram_group([land])[0])
    assert max(m) - min(m) <= 1


def test_the_carousel_mat_is_deeper_than_a_single_posts_hairline(tmp_path):
    """A shared canvas gives the tight axis only the bare margin, so a hairline
    there reads as the photo falling off the edge. The carousel mat is deeper on
    purpose; single posts keep the hairline."""
    svc = ImageService()
    assert svc.group_border_frac > svc.border_frac * 2


def test_a_deeper_mat_evens_out_a_mixed_group(tmp_path):
    """The measurable version of "it looks lopsided": worst margin over best."""
    land = make_jpeg(tmp_path / "L.JPG", size=(4000, 3000), color=(10, 10, 10))
    port = make_jpeg(tmp_path / "P.JPG", size=(3000, 3600), color=(10, 10, 10))

    def worst_ratio(svc):
        out = svc.for_instagram_group([land, port])
        return max(max(_margins(d)) / max(1, min(_margins(d))) for d in out)

    assert worst_ratio(ImageService()) < worst_ratio(ImageService(group_border_frac=0.018))
    assert worst_ratio(ImageService()) < 3.5


def _photo_box(data: bytes) -> tuple[int, int]:
    """Size of the non-white region — the photo itself, without its matte."""
    box = Image.open(io.BytesIO(data)).convert("L").point(
        lambda px: 255 if px < 200 else 0).getbbox()
    return (box[2] - box[0], box[3] - box[1])


def test_no_frame_is_cropped_to_fit_the_shared_canvas(tmp_path):
    """The whole point: white space absorbs the difference, the picture survives.
    Each frame keeps its own proportions inside the shared canvas."""
    # Both already inside Instagram's 4:5..1.91:1 window, so any change in
    # proportion here would be the carousel's doing, not the pre-existing clamp.
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000), color=(20, 30, 40))
    port = make_jpeg(tmp_path / "PORT.JPG", size=(3000, 3600), color=(20, 30, 40))
    rendered = ImageService().for_instagram_group([land, port])
    for src, data in zip((land, port), rendered):
        sw, sh = Image.open(src).size
        pw, ph = _photo_box(data)
        assert abs((pw / ph) - (sw / sh)) < 0.01


def test_group_render_stays_inside_instagrams_aspect_window(tmp_path):
    wide = make_jpeg(tmp_path / "WIDE.JPG", size=(6000, 2000))     # 3:1, outside the window
    tall = make_jpeg(tmp_path / "TALL.JPG", size=(2000, 6000))
    for data in ImageService().for_instagram_group([wide, tall]):
        assert IG_MIN_ASPECT <= _aspect(data) <= IG_MAX_ASPECT


def test_the_single_post_hairline_is_untouched(tmp_path):
    """Carousels got a deeper mat; the daily single post must not change at all."""
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000))
    svc = ImageService()
    assert svc.border_frac == 0.018
    assert _size(svc.for_instagram(land)) == (1080, 820)


def test_group_render_keeps_a_border_on_every_frame(tmp_path):
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000), color=(10, 20, 30))
    port = make_jpeg(tmp_path / "PORT.JPG", size=(3000, 4000), color=(10, 20, 30))
    for data in ImageService().for_instagram_group([land, port]):
        img = Image.open(io.BytesIO(data))
        assert img.getpixel((2, 2))[0] > 240          # white at the corner, photo is dark


def test_group_render_of_nothing_is_nothing():
    assert ImageService().for_instagram_group([]) == []


def test_single_render_is_untouched_by_the_group_path(tmp_path):
    """Regression guard: for_instagram must still hug the photo, not pad it."""
    port = make_jpeg(tmp_path / "PORT.JPG", size=(3000, 4000))
    w, h = _size(ImageService().for_instagram(port))
    assert h == 1080 and w < 1080


# --- resolution: the boundary the "renders as single posts" claim really has ---

def test_a_frame_smaller_than_the_canvas_is_not_enlarged(tmp_path):
    """The single-post path clamps its scale and never upsamples. The carousel
    path has to follow the same rule, or exactly the frames least able to take it
    get enlarged and then sharpened."""
    small = make_jpeg(tmp_path / "S.JPG", size=(800, 600), color=(10, 10, 10))
    pw, ph = _photo_box(ImageService().for_instagram_group([small])[0])
    assert (pw, ph) == (800, 600)


def test_a_small_frame_beside_a_large_one_keeps_its_native_size(tmp_path):
    """The case that hides: both sit on one canvas, so nothing looks wrong while
    one of them is quietly enlarged."""
    big = make_jpeg(tmp_path / "B.JPG", size=(4000, 3000), color=(10, 10, 10))
    small = make_jpeg(tmp_path / "S.JPG", size=(900, 675), color=(10, 10, 10))
    out = ImageService().for_instagram_group([big, small])
    assert _size(out[0]) == _size(out[1])          # one shared canvas
    assert _photo_box(out[1]) == (900, 675)        # drawn at native, not stretched
    assert _photo_box(out[0])[0] > 900             # the large one is unaffected


def test_the_canvas_shrinks_rather_than_padding_a_clamped_frame(tmp_path):
    """A clamped frame must not leave a band of mat where a photo should be."""
    small = make_jpeg(tmp_path / "S.JPG", size=(800, 600), color=(10, 10, 10))
    svc = ImageService()
    W, H = _size(svc.for_instagram_group([small])[0])
    margin = round(svc.target_width * svc.group_border_frac)
    assert (W, H) == (800 + 2 * margin, 600 + 2 * margin)


# --- content: assertions that a flat fill could not have made ---

def test_each_frame_lands_in_its_own_slot(tmp_path):
    """With flat test images two frames of one shape are indistinguishable, so a
    swapped carousel order would pass. These are distinguishable."""
    from tests.conftest import corner_colour, make_pattern_jpeg
    a = make_pattern_jpeg(tmp_path / "A.JPG", size=(1600, 1200), seed=1)
    b = make_pattern_jpeg(tmp_path / "B.JPG", size=(1600, 1200), seed=3)
    out = ImageService().for_instagram_group([a, b])
    assert corner_colour(out[0]) != corner_colour(out[1])
    reversed_out = ImageService().for_instagram_group([b, a])
    assert corner_colour(reversed_out[0]) == corner_colour(out[1])


def test_the_group_render_is_deterministic(tmp_path):
    """Byte-for-byte on re-render, with real content rather than a flat fill."""
    from tests.conftest import make_pattern_jpeg
    a = make_pattern_jpeg(tmp_path / "A.JPG", size=(2000, 1500), seed=2)
    b = make_pattern_jpeg(tmp_path / "B.JPG", size=(2000, 1500), seed=5)
    assert ImageService().for_instagram_group([a, b]) == \
           ImageService().for_instagram_group([a, b])


def test_a_high_entropy_frame_still_encodes(tmp_path):
    """Pillow's default MAXBLOCK overflows on noisy frames with optimize=True."""
    from tests.conftest import make_pattern_jpeg
    noisy = make_pattern_jpeg(tmp_path / "N.JPG", size=(1600, 1200), seed=7)
    assert ImageService().for_instagram_group([noisy])[0]
    assert ImageService().for_instagram(noisy)


def test_the_encoder_block_limit_is_raised(tmp_path):
    """Pillow's 64KB default overflows with optimize=True on high-entropy frames.
    The value is the guard, so the value is what gets pinned — deleting the line
    left the whole suite green."""
    from PIL import ImageFile
    assert ImageFile.MAXBLOCK >= 1024 * 1024
