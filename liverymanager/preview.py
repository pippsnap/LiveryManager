"""Livery thumbnails.

Liveries ship the aircraft-selector icon X-Plane renders (``*_icon11.png``),
which makes a perfect preview. Anything else is downscaled on demand and
cached, because livery textures are routinely 8 MB fuselage sheets.

Pillow is optional. Without it, small images are served untouched and large
ones are skipped rather than sent to the browser at full size.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .config import cache_dir
from .models import Livery

THUMB_SIZE = (480, 300)

#: Largest image served unprocessed when Pillow is not installed.
_RAW_LIMIT_BYTES = 1_500_000

try:  # pragma: no cover - depends on the environment
    from PIL import Image

    HAVE_PILLOW = True
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    HAVE_PILLOW = False


def thumb_cache_dir() -> Path:
    path = cache_dir() / "thumbs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cache_key(source: Path, size: tuple[int, int]) -> Path:
    try:
        stat = source.stat()
        stamp = f"{stat.st_mtime_ns}-{stat.st_size}"
    except OSError:
        stamp = "0"
    digest = hashlib.sha1(f"{source}|{stamp}|{size}".encode("utf-8", "surrogateescape")).hexdigest()[:20]
    return thumb_cache_dir() / f"{digest}.png"


def thumbnail(livery: Livery, size: tuple[int, int] = THUMB_SIZE) -> tuple[bytes, str] | None:
    """Return ``(image_bytes, content_type)`` for a livery, or None."""
    source = livery.preview
    if source is None or not source.is_file():
        return None

    cached = _cache_key(source, size)
    if cached.is_file():
        try:
            return cached.read_bytes(), "image/png"
        except OSError:
            pass

    if not HAVE_PILLOW:
        try:
            if source.stat().st_size <= _RAW_LIMIT_BYTES and source.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                content_type = "image/png" if source.suffix.lower() == ".png" else "image/jpeg"
                return source.read_bytes(), content_type
        except OSError:
            return None
        return None

    try:
        with Image.open(source) as image:
            image.draft("RGB", size)  # cheap pre-scale for JPEG sources
            image = image.convert("RGBA")
            image.thumbnail(size, Image.LANCZOS)
            flattened = Image.new("RGBA", image.size, (24, 27, 34, 255))
            flattened.alpha_composite(image)
            data = _encode(flattened.convert("RGB"))
    except Exception:
        # Unsupported DDS variants and truncated files are common in the wild;
        # a missing thumbnail is never worth failing a request over.
        return None

    try:
        cached.write_bytes(data)
    except OSError:
        pass
    return data, "image/png"


def _encode(image) -> bytes:
    import io

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def clear_cache() -> int:
    """Delete cached thumbnails; returns how many files were removed."""
    removed = 0
    for path in thumb_cache_dir().glob("*.png"):
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed
