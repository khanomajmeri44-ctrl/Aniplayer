from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from ..rules.paths import safe_basename
from .ports import FontConfiguration

FONT_EXTENSIONS = {".otf", ".ttf", ".woff", ".woff2"}

FONT_ARCHIVE_EXTENSIONS = {".zip"}

SYSTEM_FONT_DIRS = (
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "/var/lib/defoma/fontconfig.d",
    "~/.fonts",
    "~/.local/share/fonts",
    "C:/Windows/Fonts",
)


class FontConflictError(ValueError):
    def __init__(self, duplicates: list[str]):
        self.duplicates = sorted(set(str(item) for item in duplicates if item))
        super().__init__("font already exists")


def subtitle_font_catalog_stamp(fonts_dir: Path) -> str:
    parts: list[str] = []
    try:
        candidates = sorted(fonts_dir.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        candidates = []
    for path in candidates[:512]:
        if not path.is_file() or path.suffix.lower() not in FONT_EXTENSIONS:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        parts.append(f"{path.name}\0{stat.st_size}\0{stat.st_mtime_ns}")
    return hashlib.sha256("\n".join(parts).encode("utf-8", "surrogateescape")).hexdigest()[:16]


def safe_font_upload_name(filename: str) -> str:
    base = safe_basename(filename)
    suffix = Path(base).suffix.lower()
    if suffix not in FONT_EXTENSIONS:
        raise ValueError("unsupported font format")
    stem = Path(base).stem.strip() or "subtitle-font"
    stem = re.sub(r"[^\w.\-\u4e00-\u9fff]+", ".", stem, flags=re.UNICODE).strip(".-_")[:80] or "subtitle-font"
    return safe_basename(f"{stem}{suffix}")


def safe_font_archive_name(filename: str) -> str:
    base = safe_basename(filename)
    suffix = Path(base).suffix.lower()
    if suffix not in FONT_ARCHIVE_EXTENSIONS:
        raise ValueError("unsupported font archive format")
    return base


def unique_font_target(settings: FontConfiguration, filename: str) -> Path:
    target = font_target(settings, filename)
    if not target.exists():
        return target
    font_dir = target.parent
    stem = target.stem
    suffix = target.suffix
    for index in range(2, 1000):
        candidate = (font_dir / f"{stem}.{index}{suffix}").resolve()
        candidate.relative_to(settings.static_dir.resolve())
        if not candidate.exists():
            return candidate
    raise ValueError("unable to allocate font filename")


def font_target(settings: FontConfiguration, filename: str) -> Path:
    font_dir = (settings.static_dir / "fonts").resolve()
    font_dir.mkdir(parents=True, exist_ok=True)
    root = settings.static_dir.resolve()
    target = (font_dir / safe_font_upload_name(filename)).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError("invalid font target") from None
    return target


def system_font_roots() -> list[Path]:
    roots: list[Path] = []
    for raw in SYSTEM_FONT_DIRS:
        try:
            path = Path(os.path.expanduser(raw)).resolve()
        except OSError:
            continue
        if path.is_dir() and path not in roots:
            roots.append(path)
    return roots
