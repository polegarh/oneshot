import io
from datetime import datetime

from PIL import Image

from oneshot.services import images
from oneshot.services.images import ImageService
from tests.conftest import make_jpeg

svc = ImageService()


def _dims(data: bytes):
    return Image.open(io.BytesIO(data)).size


def _img(data):
    return Image.open(io.BytesIO(data)).convert("RGB")


def _white(px):
    return all(c >= 250 for c in px)          # tolerate JPEG noise in flat white


def _photo_width(im):
    w, h = im.size
    xs = [x for x in range(w) if not _white(im.getpixel((x, h // 2)))]
    return (max(xs) - min(xs) + 1) if xs else 0


def test_thumbnail_caps_long_edge(tmp_path):
    src = make_jpeg(tmp_path / "a.jpg", size=(4000, 3000))
    assert _dims(svc.thumbnail(src, max_edge=1568)) == (1568, 1176)


def test_thumbnail_does_not_upscale(tmp_path):
    src = make_jpeg(tmp_path / "small.jpg", size=(800, 600))
    assert _dims(svc.thumbnail(src, max_edge=1568)) == (800, 600)


def test_for_instagram_lands_full_frame_on_white_matte(tmp_path):
    src = make_jpeg(tmp_path / "land.jpg", size=(6000, 4000), color=(20, 60, 120))  # 3:2
    data = svc.for_instagram(src)
    im = _img(data)
    w, h = im.size
    assert w == svc.target_width
    assert images.IG_MIN_ASPECT <= w / h <= images.IG_MAX_ASPECT
    assert len(data) <= images.IG_MAX_BYTES
    for xy in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]:
        assert _white(im.getpixel(xy))
    assert not _white(im.getpixel((w // 2, h // 2)))


def test_for_instagram_does_not_upscale_small_source(tmp_path):
    src = make_jpeg(tmp_path / "tiny.jpg", size=(600, 400), color=(10, 20, 30))
    assert _photo_width(_img(svc.for_instagram(src))) <= 600 + 2


def test_for_instagram_crops_tall_portrait_to_even_border(tmp_path):
    src = make_jpeg(tmp_path / "tall.jpg", size=(2000, 5000), color=(20, 60, 120))  # 0.4, below 4:5
    im = _img(svc.for_instagram(src))
    w, h = im.size
    assert w / h >= images.IG_MIN_ASPECT - 1e-6
    # border is even on all four sides (crop, not pad): side margin == top margin
    left = next(i for i in range(w) if not _white(im.getpixel((i, h // 2))))
    top = next(i for i in range(h) if not _white(im.getpixel((w // 2, i))))
    assert abs(left - top) <= 2


def test_for_instagram_crops_ultrawide_into_bounds(tmp_path):
    src = make_jpeg(tmp_path / "wide.jpg", size=(6000, 1200), color=(20, 60, 120))  # 5.0, above 1.91
    im = _img(svc.for_instagram(src))
    w, h = im.size
    assert w / h <= images.IG_MAX_ASPECT + 1e-6
    left = next(i for i in range(w) if not _white(im.getpixel((i, h // 2))))
    top = next(i for i in range(h) if not _white(im.getpixel((w // 2, i))))
    assert abs(left - top) <= 2


def test_detail_full_is_capped_and_crop_is_native(tmp_path):
    src = make_jpeg(tmp_path / "fin.jpg", size=(6000, 4000))
    views = svc.detail(src, full_edge=1568, crop=1200)
    assert max(_dims(views["full"])) == 1568
    assert _dims(views["crop"]) == (1200, 1200)


def test_detail_crop_clamps_to_small_image(tmp_path):
    src = make_jpeg(tmp_path / "small.jpg", size=(900, 700))
    assert _dims(svc.detail(src, crop=1200)["crop"]) == (900, 700)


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
    (tmp_path / ".thumbs").mkdir()
    make_jpeg(tmp_path / ".thumbs" / "a.jpg")
    assert [p.name for p in images.list_jpegs(tmp_path)] == ["a.jpg", "b.jpg"]
