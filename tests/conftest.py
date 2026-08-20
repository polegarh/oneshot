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
