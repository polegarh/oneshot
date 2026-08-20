from __future__ import annotations

import io
import math
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageCms, ImageFilter, ImageOps

JPEG_EXTS = {".jpg", ".jpeg", ".jpe"}

IG_MIN_ASPECT = 4 / 5
IG_MAX_ASPECT = 1.91
IG_MAX_BYTES = 8 * 1024 * 1024
IG_TARGET_WIDTH = 1080          # larger uploads just get recompressed harder by IG
BORDER_FRAC = 0.05


def is_jpeg(path: Path) -> bool:
    return path.suffix.lower() in JPEG_EXTS


def list_jpegs(folder: Path) -> list[Path]:
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and is_jpeg(p) and p.parent.name != ".thumbs"
    )


def _load_upright(path: Path) -> Image.Image:
    img = ImageOps.exif_transpose(Image.open(path))
    return img if img.mode == "RGB" else img.convert("RGB")


def _encode_jpeg(img: Image.Image, quality: int, max_bytes: int | None = None,
                 subsampling: int | None = None) -> bytes:
    q = quality
    while True:
        buf = io.BytesIO()
        kwargs = dict(format="JPEG", quality=q, optimize=True)
        if subsampling is not None:
            kwargs["subsampling"] = subsampling
        img.save(buf, **kwargs)
        data = buf.getvalue()
        if max_bytes is None or len(data) <= max_bytes or q <= 40:
            return data
        q -= 5


def _to_srgb(img: Image.Image) -> Image.Image:
    """Convert via the embedded profile so wide-gamut files don't render dull on IG."""
    icc = img.info.get("icc_profile")
    if icc:
        try:
            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            dst = ImageCms.createProfile("sRGB")
            return ImageCms.profileToProfile(img, src, dst, outputMode="RGB")
        except Exception:
            pass
    return img.convert("RGB") if img.mode != "RGB" else img


def _fit_long_edge(img: Image.Image, max_edge: int) -> Image.Image:
    w, h = img.size
    scale = max_edge / max(w, h)
    if scale >= 1:
        return img
    return img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)


def downscale(path: Path, max_edge: int = 768, quality: int = 80) -> bytes:
    """Cheap thumbnail for stage-1 ranking. Too small to judge focus (that's stage 2)."""
    img = _fit_long_edge(_load_upright(path), max_edge)
    return _encode_jpeg(img, quality)


def detail(path: Path, full_edge: int = 1568, crop: int = 1200,
           quality: int = 90) -> dict[str, bytes]:
    """Stage-2 finalist views: the full frame, plus a native-res center crop that
    reveals true pixel sharpness."""
    img = _load_upright(path)
    full = _fit_long_edge(img, full_edge)

    w, h = img.size
    cw, ch = min(crop, w), min(crop, h)
    left, top = (w - cw) // 2, (h - ch) // 2
    center = img.crop((left, top, left + cw, top + ch))

    return {"full": _encode_jpeg(full, quality),
            "crop": _encode_jpeg(center, quality)}


def _matte_on_white(img: Image.Image, canvas_width: int = IG_TARGET_WIDTH,
                    border_frac: float = BORDER_FRAC, bg=(255, 255, 255),
                    sharpen: bool = True) -> Image.Image:
    """Whole frame on a white matte, never cropped. Frames outside IG's aspect
    window get extra matte on the short axis instead of being cut."""
    w, h = img.size
    margin = round(canvas_width * border_frac)
    inner_w = canvas_width - 2 * margin

    # ceil/floor so the clamped aspect stays inside [4:5, 1.91], never on the edge
    min_h = math.ceil(canvas_width / IG_MAX_ASPECT)
    max_h = math.floor(canvas_width / IG_MIN_ASPECT)

    scale = min(inner_w / w, 1.0)
    canvas_h = min(max(round(h * scale) + 2 * margin, min_h), max_h)

    inner_h = canvas_h - 2 * margin
    scale = min(inner_w / w, inner_h / h, 1.0)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    photo = img.resize((nw, nh), Image.LANCZOS)
    if sharpen:
        photo = photo.filter(ImageFilter.UnsharpMask(radius=1.0, percent=60, threshold=2))

    canvas = Image.new("RGB", (canvas_width, canvas_h), bg)
    canvas.paste(photo, ((canvas_width - nw) // 2, (canvas_h - nh) // 2))
    return canvas


def ig_resize(path: Path, canvas_width: int = IG_TARGET_WIDTH, quality: int = 90,
              border: bool = True) -> bytes:
    """The upload-ready JPEG: sRGB, white matte, 1080px, sharpened, 4:4:4, under 8MB."""
    img = _to_srgb(ImageOps.exif_transpose(Image.open(path)))
    canvas = _matte_on_white(img, canvas_width=canvas_width,
                             border_frac=BORDER_FRAC if border else 0.0)
    return _encode_jpeg(canvas, quality, max_bytes=IG_MAX_BYTES, subsampling=0)


_EXIF_DT_ORIGINAL = 36867   # DateTimeOriginal, in the Exif IFD
_EXIF_DT = 306              # DateTime, top-level IFD0
_EXIF_IFD_POINTER = 0x8769


def capture_time(path: Path) -> datetime | None:
    """When the shutter fired (EXIF), so a frame belongs to its shoot day, not upload day."""
    try:
        exif = Image.open(path).getexif()
    except Exception:
        return None
    if not exif:
        return None

    raw = None
    try:
        raw = exif.get_ifd(_EXIF_IFD_POINTER).get(_EXIF_DT_ORIGINAL)
    except Exception:
        raw = None
    raw = raw or exif.get(_EXIF_DT)
    if not raw:
        return None

    try:
        return datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
