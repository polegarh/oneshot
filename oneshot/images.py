"""Image helpers: downscale for viewing, resize/crop for Instagram, EXIF capture time.

No network, no API. Pure Pillow so it is trivially testable.
"""

from __future__ import annotations

import io
import math
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps, ImageFilter

JPEG_EXTS = {".jpg", ".jpeg", ".jpe"}

# Instagram feed image constraints.
IG_MIN_ASPECT = 4 / 5      # 0.8  (tallest allowed portrait)
IG_MAX_ASPECT = 1.91       # widest allowed landscape
IG_MAX_BYTES = 8 * 1024 * 1024
# Instagram's working width. Pro consensus (and Meta's own guidance) is to hand IG
# a file at ~1080px wide so its compressor "barely has to touch it" — a bigger file
# (e.g. 1440) just gets recompressed harder. Paired with sRGB + output sharpening.
IG_TARGET_WIDTH = 1080
BORDER_FRAC = 0.05         # white matte width, as a fraction of the canvas width


def is_jpeg(path: Path) -> bool:
    return path.suffix.lower() in JPEG_EXTS


def list_jpegs(folder: Path) -> list[Path]:
    """JPEGs directly in `folder`, sorted, excluding our own .thumbs output."""
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and is_jpeg(p) and p.parent.name != ".thumbs"
    )


def _load_upright(path: Path) -> Image.Image:
    """Open, apply EXIF orientation, drop to RGB (JPEG can't hold alpha)."""
    from PIL import ImageOps

    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")
    return img


def _encode_jpeg(img: Image.Image, quality: int, max_bytes: int | None = None,
                 subsampling: int | None = None) -> bytes:
    """Encode to JPEG, stepping quality down until under max_bytes (if given).

    subsampling=0 forces 4:4:4 (full chroma) — sharper colored edges, used for
    the publish path. Left None (Pillow default) for cheap ranking thumbnails.
    """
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
    """Color-managed convert to sRGB via the embedded profile, so wide-gamut
    (AdobeRGB) files don't render dull/shifted on Instagram. Falls back to a
    plain RGB convert when there's no profile or littlecms isn't available."""
    icc = img.info.get("icc_profile")
    if icc:
        try:
            from PIL import ImageCms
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
    """Small JPEG for the STAGE 1 coarse pass (shortlisting, not the final pick).

    768px long edge is deliberately small: ~525 vision tokens/image vs ~2,100
    at 1568px, which matters a lot across 25-30 frames a day. Vibe, composition,
    moment, and light read fine here. Sharpness does NOT — you can't tell soft
    from tack-sharp at this size, so focus is judged in stage 2 (see `detail`).
    """
    img = _fit_long_edge(_load_upright(path), max_edge)
    return _encode_jpeg(img, quality)


def detail(path: Path, full_edge: int = 1568, crop: int = 1200,
           quality: int = 90) -> dict[str, bytes]:
    """STAGE 2 sharpness gate: two high-detail views of a single finalist.

    - `full`: the whole frame at 1568px — composition + gross sharpness.
    - `crop`: a native-resolution center window (no downscale) — this shows the
      TRUE pixel sharpness, so accidental softness / motion blur can't hide.

    Only run this on the ~5 finalists, never the whole day's take.
    """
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
    """Put the WHOLE frame on a clean white matte — never crop.

    The canvas is a fixed `canvas_width` (Instagram's working width). The photo is
    scaled to sit inside a uniform white border, but never upscaled past native.
    If the frame is taller than IG's 4:5 limit, the canvas is capped at 4:5 and the
    photo is fit inside with extra side-matte (still whole, just more white) — and
    likewise a hair of top/bottom matte if it's wider than 1.91:1. A gentle output
    sharpen counters the softening from downscaling.
    """
    w, h = img.size
    margin = round(canvas_width * border_frac)
    inner_w = canvas_width - 2 * margin

    # IG aspect window, expressed as canvas-height bounds at this width. Round
    # conservatively (ceil min, floor max) so the final aspect stays INSIDE [4:5, 1.91].
    min_h = math.ceil(canvas_width / IG_MAX_ASPECT)     # widest landscape (1.91:1)
    max_h = math.floor(canvas_width / IG_MIN_ASPECT)    # tallest portrait (4:5)

    # first pass: size the photo to the inner width (never upscaling), see how tall
    # the uniform-border canvas would be, then clamp that height into the window
    scale = min(inner_w / w, 1.0)
    canvas_h = min(max(round(h * scale) + 2 * margin, min_h), max_h)

    # final pass: fit the photo inside the (possibly capped) inner box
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
    """Instagram-ready JPEG from the ORIGINAL (never a thumbnail).

    The settings pros use so IG's recompression does the least damage: sRGB
    color-managed; the full frame on a clean white matte (no crop); sized to IG's
    ~1080px working width so it barely has to resize; gently sharpened to survive
    recompression; quality ~90, 4:4:4 chroma, well under 8MB.
    """
    img = ImageOps.exif_transpose(Image.open(path))   # honor rotation
    img = _to_srgb(img)                                # color fix, yields RGB
    canvas = _matte_on_white(img, canvas_width=canvas_width,
                             border_frac=BORDER_FRAC if border else 0.0)
    return _encode_jpeg(canvas, quality, max_bytes=IG_MAX_BYTES, subsampling=0)


_EXIF_DT_ORIGINAL = 36867   # DateTimeOriginal, inside the Exif IFD
_EXIF_DT = 306              # DateTime, top-level IFD0
_EXIF_IFD_POINTER = 0x8769


def capture_time(path: Path) -> datetime | None:
    """When the shutter fired, per EXIF. This is 'yesterday', not upload time.

    A frame shot Tuesday that lands Wednesday still belongs to Tuesday.
    """
    try:
        exif = Image.open(path).getexif()
    except Exception:
        return None
    if not exif:
        return None

    raw = None
    try:
        ifd = exif.get_ifd(_EXIF_IFD_POINTER)
        raw = ifd.get(_EXIF_DT_ORIGINAL)
    except Exception:
        raw = None
    if not raw:
        raw = exif.get(_EXIF_DT)
    if not raw:
        return None

    try:
        return datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
