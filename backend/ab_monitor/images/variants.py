"""Bounded still-image derivatives; originals and animated content stay intact."""

from __future__ import annotations

import io
import threading
from collections.abc import Callable

from PIL import Image, ImageOps, UnidentifiedImageError

SIZES = frozenset({192, 384, 768})
_SLOTS = threading.BoundedSemaphore(2)
_MAX_PIXELS = 40_000_000
_MAX_DIMENSION = 16_384


def web_thumbnail(content: bytes, size: int, checkpoint: Callable[[], None]) -> bytes | None:
    """Return a smaller WebP or None to serve the original without losing content.

    Two decoders maximum, including a cancelled caller until its native decoder
    returns. Header bounds are checked before loading pixels. JPEG draft avoids
    decoding multi-megapixel portraits at full resolution just for a small card.
    """
    checkpoint()
    while not _SLOTS.acquire(timeout=0.05):
        checkpoint()
    try:
        checkpoint()
        with Image.open(io.BytesIO(content)) as image:
            width, height = image.size
            if (
                width * height > _MAX_PIXELS
                or max(width, height) > _MAX_DIMENSION
                or getattr(image, "is_animated", False)
            ):
                return None
            if max(width, height) <= size:
                return None
            image.draft("RGB", (size, size))
            checkpoint()
            with ImageOps.exif_transpose(image) as oriented:
                oriented.thumbnail((size, size), Image.Resampling.LANCZOS)
                checkpoint()
                with oriented.convert(
                    "RGBA" if "A" in oriented.getbands() or "transparency" in oriented.info else "RGB"
                ) as pixels:
                    output = io.BytesIO()
                    profile = oriented.info.get("icc_profile")
                    options = {"icc_profile": profile} if isinstance(profile, bytes) and len(profile) <= 65_536 else {}
                    pixels.save(output, "WEBP", quality=84, method=4, **options)
                    value = output.getvalue()
                checkpoint()
                return value if len(value) < min(len(content), 256 * 1024) else None
    except InterruptedError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        # Decoder/format compatibility must not turn an existing image into an
        # error or silently flatten animations. No failed derivative is stored.
        return None
    finally:
        _SLOTS.release()
