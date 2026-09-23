import io
from datetime import datetime

import piexif
from PIL import Image


def make_jpeg(path, size=(4000, 3000), color=(120, 130, 140), capture: datetime | None = None):
    """Write a test JPEG, optionally with an EXIF DateTimeOriginal."""
    img = Image.new("RGB", size, color)
    exif_bytes = None
    if capture is not None:
        stamp = capture.strftime("%Y:%m:%d %H:%M:%S").encode()
        exif = {"0th": {}, "Exif": {piexif.ExifIFD.DateTimeOriginal: stamp}}
        exif_bytes = piexif.dump(exif)
    buf = io.BytesIO()
    if exif_bytes:
        img.save(buf, format="JPEG", exif=exif_bytes)
    else:
        img.save(buf, format="JPEG")
    path.write_bytes(buf.getvalue())
    return path


def make_pattern_jpeg(path, size=(1600, 1200), seed=0):
    """A JPEG with distinguishable content, unlike the flat fill above.

    A solid colour survives resize, LANCZOS, sharpening and JPEG encoding
    unchanged, so a test using one can assert sizes but nothing about the image:
    two frames of the same shape are identical in the output, and a test meaning
    to check which frame landed in which carousel slot passes on a swap. This
    writes a deterministic gradient plus a seed-coloured corner block so frames
    are told apart and resampling actually shows up.
    """
    w, h = size
    img = Image.new("RGB", size)
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = ((x * 255) // w, (y * 255) // h, (x + y + seed * 40) % 256)
    block = Image.new("RGB", (max(4, w // 8), max(4, h // 8)),
                      ((seed * 60) % 256, 255 - (seed * 37) % 256, (seed * 91) % 256))
    img.paste(block, (0, 0))
    img.save(path, format="JPEG", quality=95)
    return path


def corner_colour(data: bytes):
    """The seed block's colour as it survives the pipeline, for identifying which
    source frame produced a rendered frame."""
    img = Image.open(io.BytesIO(data))
    W, H = img.size
    # step inside the mat, then into the block
    return img.convert("RGB").getpixel((W // 5, H // 5))
