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


def test_group_render_gives_every_frame_the_covers_aspect(tmp_path):
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000))
    port = make_jpeg(tmp_path / "PORT.JPG", size=(3000, 4000))
    square = make_jpeg(tmp_path / "SQ.JPG", size=(3000, 3000))

    out = ImageService().for_instagram_group([land, port, square])

    assert len({_size(o) for o in out}) == 1      # one shape, so Meta's crop does nothing


def test_group_render_follows_the_cover_not_a_fixed_shape(tmp_path):
    land = make_jpeg(tmp_path / "LAND.JPG", size=(4000, 3000))
    port = make_jpeg(tmp_path / "PORT.JPG", size=(3000, 4000))

    led_by_landscape = ImageService().for_instagram_group([land, port])
    led_by_portrait = ImageService().for_instagram_group([port, land])

    assert _aspect(led_by_landscape[0]) > 1
    assert _aspect(led_by_portrait[0]) < 1


def test_group_render_stays_inside_instagrams_aspect_window(tmp_path):
    wide = make_jpeg(tmp_path / "WIDE.JPG", size=(6000, 2000))     # 3:1, outside the window
    tall = make_jpeg(tmp_path / "TALL.JPG", size=(2000, 6000))
    for data in ImageService().for_instagram_group([wide, tall]):
        assert IG_MIN_ASPECT <= _aspect(data) <= IG_MAX_ASPECT


def test_cover_renders_the_same_in_a_group_as_it_does_alone(tmp_path):
    """The look of a single post must not change just because it leads a carousel."""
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
