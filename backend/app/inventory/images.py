"""Decode and normalize resource images before any database write."""

from base64 import b64encode
from io import BytesIO
from struct import error as StructError

MAX_IMAGE_BYTES = 768 * 1024
MAX_UPLOAD_BYTES = MAX_IMAGE_BYTES + 128 * 1024
IMAGE_ATTRIBUTE = "_livenet_image"


class InvalidImage(Exception):
    pass


def encode_image(upload):
    from PIL import Image, ImageOps

    raw = upload.stream.read(MAX_IMAGE_BYTES + 1)
    if len(raw) > MAX_IMAGE_BYTES:
        raise InvalidImage("Choose an image no larger than 768 KiB.")
    try:
        with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as source:
            if max(source.size) > 4096 or getattr(source, "is_animated", False):
                raise InvalidImage("Choose a still image up to 4096 pixels wide and tall.")
            source.verify()
        with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as source:
            image = ImageOps.exif_transpose(source)
            image.thumbnail((1200, 1200))
            image = image.convert("RGBA" if image.has_transparency_data else "RGB")
            output = BytesIO()
            image.save(output, format="WEBP", quality=80)
    except (OSError, SyntaxError, ValueError, StructError,
            Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise InvalidImage("Choose a valid JPEG, PNG or WebP image.") from None
    if output.tell() > MAX_IMAGE_BYTES:
        raise InvalidImage("Choose a less detailed image or reduce its dimensions.")
    return b64encode(output.getvalue()).decode("ascii")
