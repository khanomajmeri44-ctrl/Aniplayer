"""Translate tracked on-screen text using the existing model and bounded requests."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ..aisubs.translation import ModelClient, build_glossary, translate_batch
from .tracking import TextTrack

_CACHE_VERSION = 3
_MAX_BATCH_SIZE = 16
_MAX_BATCH_CHARS = 2400


def translate_tracks(
    model: ModelClient, tracks: list[TextTrack], stored: Any, *, title: str,
    signature: str, sleep: Callable[[float], None], checkpoint: Callable[[], None],
    persist: Callable[[dict[str, Any]], None],
) -> dict[str, str]:
    by_key: dict[str, TextTrack] = {}
    for track in tracks:
        by_key.setdefault(track.translation_key, track)
    compatible = (isinstance(stored, Mapping)
                  and stored.get("version") == _CACHE_VERSION
                  and stored.get("signature") == signature)
    old = stored.get("translations") if compatible else None
    translations = {key: value for key, value in old.items()
                    if key in by_key and isinstance(value, str) and value.strip()} if isinstance(old, dict) else {}
    old_skips = stored.get("skipped") if compatible else None
    skipped = {key for key in old_skips if isinstance(key, str) and key in by_key} if isinstance(old_skips, list) else set()
    pending: list[dict[str, Any]] = []
    cue_keys: dict[str, str] = {}
    for index, (key, track) in enumerate(by_key.items(), start=1):
        if key in translations or key in skipped:
            continue
        cue_id = f"t{index:05d}"
        box = track.reference_box
        ratio = box.height / max(1, box.width) if track.vertical else box.width / max(1, box.height)
        max_lines = 1 if track.kind in {"scene", "vertical"} else 2
        pending.append({"id": cue_id, "text": track.text, "region": {
            "type": track.kind, "width": round(box.width), "height": round(box.height),
            "max_lines": max_lines, "max_chars": max(2, round(ratio * max_lines * 1.5)),
        }})
        cue_keys[cue_id] = key
    if not pending:
        return translations
    glossary = stored.get("glossary") if compatible else None
    if not isinstance(glossary, dict):
        checkpoint()
        glossary = build_glossary(model, pending, title, sleep=sleep)

    offset = 0
    empty_batches = 0
    while offset < len(pending):
        checkpoint()
        batch = [pending[offset]]
        characters = len(batch[0]["text"])
        for cue in pending[offset + 1:offset + _MAX_BATCH_SIZE]:
            characters += len(cue["text"])
            if characters > _MAX_BATCH_CHARS:
                break
            batch.append(cue)
        previous = [cue["text"] for cue in pending[max(0, offset - 3):offset]]
        outcome = translate_batch(model, batch, title=title, glossary=glossary,
                                  previous_lines=previous, visual=True, sleep=sleep)
        checkpoint()
        for cue_id, zh in outcome.lines.items():
            translations[cue_keys[cue_id]] = zh
        skipped.update(cue_keys[cue_id] for cue_id in outcome.skipped)
        persist({"version": _CACHE_VERSION, "signature": signature,
                 "glossary": glossary, "translations": dict(translations), "skipped": sorted(skipped)})
        empty_batches = 0 if outcome.lines or outcome.skipped else empty_batches + 1
        if empty_batches >= 2:
            break
        offset += len(batch)
    return translations


def shorten_translation(model: ModelClient, track: TextTrack, text: str, *,
                        title: str, sleep: Callable[[float], None]) -> str:
    box = track.reference_box
    outcome = translate_batch(model, [{
        "id": "t00001",
        "text": track.text,
        "region": {"type": track.kind, "width": round(box.width), "height": round(box.height),
                   "max_lines": 1, "max_chars": max(1, round(len(text) * 0.65)), "current_zh": text},
    }], title=title, visual=True, sleep=sleep, max_retries=0)
    candidate = outcome.lines.get("t00001", "")
    return candidate if candidate and len(candidate) < len(text) else ""
