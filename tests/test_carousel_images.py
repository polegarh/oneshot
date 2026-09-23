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


def test_a_uniform_shape_group_renders_exactly_as_single_posts(tmp_path):
    """Padding is only the price of mixing shapes. An all-landscape carousel must
    look exactly like the single posts it replaces."""
    a = make_jpeg(tmp_path / "A.JPG", size=(4000, 3000))
    b = make_jpeg(tmp_path / "B.JPG", size=(6000, 4500))
    svc = ImageService()
    out = svc.for_instagram_group([a, b])
    assert _size(out[0]) == _size(out[1]) == _size(svc.for_instagram(a))


def _photo_box(data: bytes) -> tuple[int, int]:
    """Size of the non-white region — the photo itself, without its matte."""
    img = Image.open(io.BytesIO(data)).convert("L")
    dark = img.point(lambda px: 255 if px < 200 else 0)
    return dark.getbbox()[2:] and (dark.getbbox()[2] - dark.getbbox()[0],
                                   dark.getbbox()[3] - dark.getbbox()[1])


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


def test_a_group_of_one_renders_the_same_as_a_single_post(tmp_path):
    """The look of a single post must not change just because it went through the
    carousel path."""
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000))
    svc = ImageService()
    assert _size(svc.for_instagram_group([land])[0]) == _size(svc.for_instagram(land))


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
