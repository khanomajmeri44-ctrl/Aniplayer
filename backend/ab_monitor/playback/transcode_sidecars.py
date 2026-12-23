"""Select one version of the sidecar passed to the FFmpeg burn filter."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from stat import S_ISLNK, S_ISREG
from typing import Any

from ..media_storage import MediaStorageBusy, MediaStorageHang
from .files import media_file_version
from .subtitle_mutations import subtitle_version_id
from .subtitle_rules import subtitle_resolved_path_id
from .transcode_cache import TranscodeLifecycleCache
from .transcode_input import TranscodeFileBinding, TranscodeInputChanged, TranscodeInputUnavailable

_STYLE_INPUT_LIMIT = 20 * 1024 * 1024


def _bindings(
    cache: TranscodeLifecycleCache, path: Path, *, allow_link: bool = False,
) -> tuple[TranscodeFileBinding, TranscodeFileBinding]:
    try:
        observed = cache.subtitle_stat(path)
        entry = TranscodeFileBinding(path, media_file_version(observed))
        if S_ISREG(observed.st_mode):
            return entry, entry
        if allow_link and S_ISLNK(observed.st_mode):
            return entry, cache.subtitle_link_target(entry)
    except InterruptedError:
        raise
    except (FileNotFoundError, NotADirectoryError):
        raise TranscodeInputChanged(subtitle=True) from None
    except (OSError, MediaStorageBusy, MediaStorageHang):
        raise TranscodeInputUnavailable from None
    raise TranscodeInputChanged(subtitle=True)


def prepare_transcode_sidecar(
    cache: TranscodeLifecycleCache, path: Path, subtitle_id: str, style: Any,
) -> tuple[tuple[TranscodeFileBinding, ...], str]:
    entry, original = _bindings(cache, path, allow_link=True)
    # The resolver has already authorized the path. Check a versioned ID again
    # against the file observed after resolution. Historical IDs were path-only.
    version_id = subtitle_version_id(path, entry.version, target_version=original.version)
    accepted_ids = {version_id, subtitle_version_id(path, entry.version), subtitle_resolved_path_id(original.path)}
    if re.fullmatch(r"[a-f0-9]{24}", subtitle_id) and subtitle_id not in accepted_ids:
        raise TranscodeInputChanged(subtitle=True)
    if not isinstance(style, dict) or not style or original.version[2] > _STYLE_INPUT_LIMIT:
        return (original,), version_id

    from ..aisubs.subtitle_output import is_dynamic_ai_ass, restyle_ai_ass, subtitle_style_fingerprint

    try:
        raw_text = cache.subtitle_text(original)
        if not is_dynamic_ai_ass(raw_text):
            return (original,), version_id
        font = str(style.get("_resolved_font_family") or "").strip()
        prefs = {key: value for key, value in style.items() if not str(key).startswith("_")}
        fingerprint = subtitle_style_fingerprint(prefs, font_family=font)
        cache_key = hashlib.sha256(f"burn-ass-v2:{version_id}:{fingerprint}".encode("ascii")).hexdigest()
        styled_path = cache.publish_styled_subtitle(
            cache_key, lambda: restyle_ai_ass(raw_text, prefs, font_family=font or None, source_font_family=font or None),
        )
    except InterruptedError:
        raise
    except (OSError, TranscodeInputUnavailable, MediaStorageBusy, MediaStorageHang):
        return (original,), version_id
    _, prepared = _bindings(cache, styled_path)
    return (original, prepared), f"{version_id}:style={fingerprint}:{prepared.version}"
