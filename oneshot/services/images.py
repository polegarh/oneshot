from __future__ import annotations

import io
import math
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageCms, ImageFile, ImageFilter, ImageOps

JPEG_EXTS = {".jpg", ".jpeg", ".jpe"}

IG_MIN_ASPECT = 4 / 5
# Pillow buffers an optimized JPEG scan in one block; the 64KB default overflows
# on very high-entropy frames and raises "broken data stream when writing image
# file". Costs nothing when the frame is ordinary.
ImageFile.MAXBLOCK = 4 * 1024 * 1024

IG_MAX_ASPECT = 1.91
IG_MAX_BYTES = 8 * 1024 * 1024


def is_jpeg(path: Path) -> bool:
    return path.suffix.lower() in JPEG_EXTS


def list_jpegs(folder: Path) -> list[Path]:
    return sorted(
        p for p in Path(folder).iterdir()
        if p.is_file() and is_jpeg(p) and p.parent.name != ".thumbs"
    )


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


def _load_upright(path: Path) -> Image.Image:
    img = ImageOps.exif_transpose(Image.open(path))
    return img if img.mode == "RGB" else img.convert("RGB")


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


def _crop_to_ig_aspect(img: Image.Image) -> Image.Image:
    """Center-crop only if the frame is outside Instagram's aspect window."""
    w, h = img.size
    ar = w / h
    if ar < IG_MIN_ASPECT:              # too tall -> trim top/bottom
        new_h = round(w / IG_MIN_ASPECT)
        top = (h - new_h) // 2
        return img.crop((0, top, w, top + new_h))
    if ar > IG_MAX_ASPECT:              # too wide -> trim sides
        new_w = round(h * IG_MAX_ASPECT)
        left = (w - new_w) // 2
        return img.crop((left, 0, left + new_w, h))
    return img


def _fit_long_edge(img: Image.Image, max_edge: int) -> Image.Image:
    w, h = img.size
    scale = max_edge / max(w, h)
    if scale >= 1:
        return img
    return img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)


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


class ImageService:
    """Renders photos for the two ranking stages and for upload. Instance config
    controls the Instagram output."""

    def __init__(self, target_width: int = 1080, border_frac: float = 0.018,
                 quality: int = 90, group_border_frac: float = 0.065):
        self.target_width = target_width
        self.border_frac = border_frac      # thin, even hairline: ~1.7% of the long edge
        self.group_border_frac = group_border_frac
        self.quality = quality

    def thumbnail(self, path: Path, max_edge: int = 768, quality: int = 80) -> bytes:
        return _encode_jpeg(_fit_long_edge(_load_upright(path), max_edge), quality)

    def detail(self, path: Path, full_edge: int = 1568, crop: int = 1200,
               quality: int = 90) -> dict[str, bytes]:
        """Full frame plus a native-res center crop that reveals true pixel sharpness."""
        img = _load_upright(path)
        w, h = img.size
        cw, ch = min(crop, w), min(crop, h)
        left, top = (w - cw) // 2, (h - ch) // 2
        center = img.crop((left, top, left + cw, top + ch))
        return {"full": _encode_jpeg(_fit_long_edge(img, full_edge), quality),
                "crop": _encode_jpeg(center, quality)}

    def for_instagram(self, path: Path, border: bool = True) -> bytes:
        """sRGB, white matte, target width, sharpened, 4:4:4, under 8MB."""
        img = _to_srgb(ImageOps.exif_transpose(Image.open(path)))
        canvas = self._matte(img, self.border_frac if border else 0.0)
        return _encode_jpeg(canvas, self.quality, max_bytes=IG_MAX_BYTES, subsampling=0)

    def for_instagram_group(self, paths: list[Path], border: bool = True) -> list[bytes]:
        """Every frame in a carousel rendered onto one shared canvas.

        Instagram crops every item in a carousel to the aspect ratio of the FIRST
        one, so items rendered at their own aspect lose the white border from the
        second frame on. The canvas here is not any one frame's shape — with a
        landscape frame and a portrait frame there is no non-arbitrary way to pick
        a winner, and whichever lost would be cropped. Instead every frame is
        scaled to the same area, the canvas is the box that holds all of them, and
        the space left over is white.

        The mat is deeper here than on a single post (group_border_frac). A single
        post's photo defines its own canvas, so a hairline sits evenly on all four
        sides. In a carousel the canvas is shared, so the axis that sets the size
        gets the bare margin while the other gets the leftover too — at a hairline
        that reads as a photo bleeding off two edges by accident rather than as a
        mounted print. A deeper mat gives the tight axis a real border and drops the
        difference between the two from roughly eight times to under three.

        So no frame is cropped, no frame is enlarged past its native size, every
        frame carries the same visual weight, and the mat reads as deliberate on
        all four sides. A set that is all one shape is never letterboxed — but it
        is not byte-identical to the single posts it replaces, because the mat is
        deeper here."""
        if not paths:
            return []
        loaded = [_to_srgb(ImageOps.exif_transpose(Image.open(p))) for p in paths]
        frac = self.group_border_frac if border else 0.0
        box, sizes = self._group_layout(loaded, frac)
        return [_encode_jpeg(self._place(img, box, size), self.quality,
                             max_bytes=IG_MAX_BYTES, subsampling=0)
                for img, size in zip(loaded, sizes)]

    def _group_layout(self, images: list[Image.Image],
                      border_frac: float) -> tuple[tuple[int, int], list[tuple[int, int]]]:
        """The shared canvas, and the size each frame is drawn at inside it.

        Equal area rather than equal height or equal width: it is the only
        normalisation that gives a landscape and a portrait frame the same
        presence on the page instead of making one of them the big one."""
        cropped = [_crop_to_ig_aspect(i).size for i in images]
        # Unit area per frame, so the shape alone decides the proportions.
        unit = [((w / h) ** 0.5, (h / w) ** 0.5) for w, h in cropped]
        span_w = max(w for w, _ in unit)
        span_h = max(h for _, h in unit)

        margin = round(self.target_width * border_frac)
        inner = self.target_width - 2 * margin
        scale = inner / max(span_w, span_h)

        # Never enlarge past native, the same rule the single-post path follows.
        # Inventing pixels and then sharpening them is the worst thing to do to the
        # frames least able to take it, so a frame smaller than its share of the
        # canvas sits smaller on the mat instead.
        sizes = []
        for (uw, uh), (sw, sh) in zip(unit, cropped):
            k = min(scale, sw / uw, sh / uh)
            sizes.append((max(1, round(uw * k)), max(1, round(uh * k))))

        # The canvas wraps what is actually drawn, so clamping a frame gives the
        # set a smaller canvas rather than a wider band of mat.
        box = (max(w for w, _ in sizes) + 2 * margin,
               max(h for _, h in sizes) + 2 * margin)
        return box, sizes

    def _place(self, img: Image.Image, box: tuple[int, int], size: tuple[int, int],
               bg=(255, 255, 255), sharpen: bool = True) -> Image.Image:
        """One frame, resized to `size` and centred on a white canvas of `box`."""
        photo = _crop_to_ig_aspect(img).resize(size, Image.LANCZOS)
        if sharpen:
            photo = photo.filter(ImageFilter.UnsharpMask(radius=1.0, percent=60, threshold=2))
        canvas = Image.new("RGB", box, bg)
        canvas.paste(photo, ((box[0] - size[0]) // 2, (box[1] - size[1]) // 2))
        return canvas

    def group_canvas(self, paths: list[Path], border: bool = True) -> tuple[int, int]:
        """The canvas a carousel of these frames will share. Exposed so the runner
        can report the shape of the post without re-rendering it."""
        if not paths:
            return (0, 0)
        loaded = [_to_srgb(ImageOps.exif_transpose(Image.open(p))) for p in paths]
        box, _ = self._group_layout(loaded, self.group_border_frac if border else 0.0)
        return box

    def _matte(self, img: Image.Image, border_frac: float, bg=(255, 255, 255),
               sharpen: bool = True) -> Image.Image:
        """A thin, even white frame on all four sides. Photos outside Instagram's
        aspect window are first cropped to the nearest allowed ratio, so the border
        stays perfectly uniform everywhere. Carousels do not come through here —
        they share a canvas, which _group_layout and _place handle."""
        img = _crop_to_ig_aspect(img)
        w, h = img.size
        margin = round(self.target_width * border_frac)
        inner = self.target_width - 2 * margin

        scale = min(inner / max(w, h), 1.0)
        nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
        box = (nw + 2 * margin, nh + 2 * margin)

        photo = img.resize((nw, nh), Image.LANCZOS)
        if sharpen:
            photo = photo.filter(ImageFilter.UnsharpMask(radius=1.0, percent=60, threshold=2))

        canvas = Image.new("RGB", box, bg)
        canvas.paste(photo, ((box[0] - nw) // 2, (box[1] - nh) // 2))
        return canvas
