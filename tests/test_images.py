import io
from datetime import datetime

from PIL import Image

from oneshot import images
from tests.conftest import make_jpeg


def _dims(data: bytes):
    return Image.open(io.BytesIO(data)).size


def test_downscale_caps_long_edge(tmp_path):
    src = make_jpeg(tmp_path / "a.jpg", size=(4000, 3000))
    w, h = _dims(images.downscale(src, max_edge=1568))
    assert max(w, h) == 1568
    assert (w, h) == (1568, 1176)


def test_downscale_does_not_upscale(tmp_path):
    src = make_jpeg(tmp_path / "small.jpg", size=(800, 600))
    assert _dims(images.downscale(src, max_edge=1568)) == (800, 600)


def _img(data):
    return Image.open(io.BytesIO(data)).convert("RGB")


def _white(px):
    return all(c >= 250 for c in px)          # tolerate JPEG noise in flat white


def _photo_width(im):
    """Width of the non-white (photo) region across the center row."""
    w, h = im.size
    xs = [x for x in range(w) if not _white(im.getpixel((x, h // 2)))]
    return (max(xs) - min(xs) + 1) if xs else 0


def test_ig_resize_lands_full_frame_on_white_matte_at_target_width(tmp_path):
    src = make_jpeg(tmp_path / "land.jpg", size=(6000, 4000), color=(20, 60, 120))  # 3:2
    data = images.ig_resize(src)
    im = _img(data)
    w, h = im.size
    assert w == images.IG_TARGET_WIDTH                # uploads at IG's ~1080 working width
    assert images.IG_MIN_ASPECT <= w / h <= images.IG_MAX_ASPECT
    assert len(data) <= images.IG_MAX_BYTES
    # all four corners are the white border; the middle is the photo
    for xy in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]:
        assert _white(im.getpixel(xy))
    assert not _white(im.getpixel((w // 2, h // 2)))


def test_ig_resize_does_not_upscale_small_source(tmp_path):
    src = make_jpeg(tmp_path / "tiny.jpg", size=(600, 400), color=(10, 20, 30))
    im = _img(images.ig_resize(src))
    assert _photo_width(im) <= 600 + 2                # photo kept native, not stretched wide


def test_ig_resize_pads_tall_portrait_without_cropping(tmp_path):
    src = make_jpeg(tmp_path / "tall.jpg", size=(2000, 5000))  # 0.4, far below 4:5
    im = _img(images.ig_resize(src))
    w, h = im.size
    assert w / h >= images.IG_MIN_ASPECT - 1e-6        # matte brings it into range
    assert _white(im.getpixel((0, h // 2)))            # extra matte on the sides = pad, not crop


def test_ig_resize_pads_ultrawide_into_bounds(tmp_path):
    src = make_jpeg(tmp_path / "wide.jpg", size=(6000, 1200))  # 5.0, above 1.91
    w, h = _dims(images.ig_resize(src))
    assert w / h <= images.IG_MAX_ASPECT + 1e-6


def test_detail_full_is_capped_and_crop_is_native(tmp_path):
    src = make_jpeg(tmp_path / "fin.jpg", size=(6000, 4000))
    views = images.detail(src, full_edge=1568, crop=1200)
    fw, fh = _dims(views["full"])
    assert max(fw, fh) == 1568                       # full frame downscaled
    cw, ch = _dims(views["crop"])
    assert (cw, ch) == (1200, 1200)                  # native-res center crop, no downscale


def test_detail_crop_clamps_to_small_image(tmp_path):
    src = make_jpeg(tmp_path / "small.jpg", size=(900, 700))
    cw, ch = _dims(images.detail(src, crop=1200)["crop"])
    assert (cw, ch) == (900, 700)                     # can't crop bigger than the source


def test_capture_time_reads_exif(tmp_path):
    shot = datetime(2026, 7, 16, 14, 30, 5)
    src = make_jpeg(tmp_path / "exif.jpg", capture=shot)
    assert images.capture_time(src) == shot


def test_capture_time_missing_returns_none(tmp_path):
    src = make_jpeg(tmp_path / "noexif.jpg", capture=None)
    assert images.capture_time(src) is None


def test_list_jpegs_ignores_thumbs(tmp_path):
    make_jpeg(tmp_path / "b.jpg")
    make_jpeg(tmp_path / "a.jpg")
    thumbs = tmp_path / ".thumbs"
    thumbs.mkdir()
    make_jpeg(thumbs / "a.jpg")
    got = [p.name for p in images.list_jpegs(tmp_path)]
    assert got == ["a.jpg", "b.jpg"]
