from __future__ import annotations

import contextlib
import hashlib
import io
import re
import struct
import urllib.parse
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..persistence.files import unique_temp_path
from ..rules.paths import safe_basename
from .font_rules import (
    FONT_ARCHIVE_EXTENSIONS,
    FONT_EXTENSIONS,
    FontConflictError,
    font_target,
    safe_font_archive_name,
    system_font_roots,
)
from .ports import FontConfiguration, ProbeCache

_T = TypeVar("_T")


def _read_sfnt_family_name(path: Path) -> str | None:
    """Read the internal OpenType/TrueType font family name (nameID 16 -> 1) for libass matching."""
    if path.suffix.lower() not in {".ttf", ".otf", ".ttc"}:
        return None
    try:
        with path.open("rb") as fh:
            header = fh.read(12)
            if len(header) < 12:
                return None
            sfnt_offset = 0
            if header[:4] == b"ttcf":
                num_fonts = struct.unpack(">I", header[8:12])[0]
                if num_fonts < 1:
                    return None
                first_offset_raw = fh.read(4)
                if len(first_offset_raw) < 4:
                    return None
                sfnt_offset = struct.unpack(">I", first_offset_raw)[0]
                fh.seek(sfnt_offset)
                header = fh.read(12)
                if len(header) < 12:
                    return None
            if header[:4] not in {b"\x00\x01\x00\x00", b"OTTO", b"true"}:
                return None
            num_tables = struct.unpack(">H", header[4:6])[0]
            if num_tables <= 0 or num_tables > 256:
                return None
            records = fh.read(num_tables * 16)
            name_offset = None
            name_length = None
            for i in range(num_tables):
                entry = records[i * 16 : (i + 1) * 16]
                if len(entry) < 16:
                    break
                if entry[:4] == b"name":
                    name_offset, name_length = struct.unpack(">II", entry[8:16])
                    break
            if name_offset is None or not name_length or name_length > 2 * 1024 * 1024:
                return None
            fh.seek(name_offset)
            table = fh.read(name_length)
            if len(table) < 6:
                return None
            _fmt, count, string_offset = struct.unpack(">HHH", table[:6])
            candidates: list[tuple[int, str]] = []
            for i in range(min(count, 2048)):
                rec_start = 6 + i * 12
                if rec_start + 12 > len(table):
                    break
                platform_id, encoding_id, language_id, name_id, length, offset = struct.unpack(
                    ">HHHHHH", table[rec_start : rec_start + 12]
                )
                if name_id not in {1, 16} or length <= 0:
                    continue
                str_start = string_offset + offset
                raw = table[str_start : str_start + length]
                if not raw:
                    continue
                text: str | None = None
                if platform_id in {0, 3}:
                    with contextlib.suppress(UnicodeDecodeError):
                        text = raw.decode("utf-16-be").strip("\x00 ").strip()
                elif platform_id == 1 and encoding_id == 0:
                    with contextlib.suppress(UnicodeDecodeError):
                        text = raw.decode("mac_roman").strip("\x00 ").strip()
                if not text or any(ord(ch) < 32 for ch in text):
                    continue
                priority = (0 if name_id == 16 else 10) + (0 if platform_id == 3 and language_id == 0x0409 else 2)
                candidates.append((priority, text))
            if not candidates:
                return None
            candidates.sort(key=lambda item: item[0])
            return candidates[0][1]
    except OSError:
        return None
    return None


class FontCatalogService:
    def __init__(
        self,
        *,
        configuration: Callable[[], FontConfiguration],
        cache: ProbeCache | None,
        select_family: Callable[[str], None],
        system_roots: Callable[[], list[Path]] = system_font_roots,
        execution: ExecutionControl | None = None,
    ) -> None:
        self._configuration, self.cache = configuration, cache
        self._select_family, self._system_roots = select_family, system_roots
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _observe(self, operation: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = operation()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    @property
    def settings(self) -> FontConfiguration:
        return self._observe(self._configuration)

    def system_font_roots(self) -> list[Path]:
        return self._observe(self._system_roots)

    def subtitle_font_entries(self) -> list[dict[str, Any]]:
        return self._observe(lambda: self._subtitle_font_entries())

    def _subtitle_font_entries(self) -> list[dict[str, Any]]:
        self.execution.checkpoint()
        font_dir = (self.settings.static_dir / "fonts").resolve()
        with contextlib.suppress(OSError):
            font_dir.mkdir(parents=True, exist_ok=True)
        root = self.settings.static_dir.resolve()
        entries: list[dict[str, Any]] = []
        try:
            candidates = sorted(
                item for item in font_dir.iterdir() if item.is_file() and item.suffix.lower() in FONT_EXTENSIONS
            )
        except OSError:
            candidates = []
        for path in candidates[:80]:
            self.execution.checkpoint()
            try:
                resolved = path.resolve()
                resolved.relative_to(root)
                stat = resolved.stat()
            except (OSError, ValueError):
                continue
            family = _read_sfnt_family_name(resolved) or Path(resolved.name).stem
            entries.append(
                {
                    "id": hashlib.sha256(str(resolved).encode("utf-8", "surrogateescape")).hexdigest()[:16],
                    "name": resolved.name,
                    "family": family,
                    "format": resolved.suffix.lower().lstrip("."),
                    "url": f"/static/fonts/{urllib.parse.quote(resolved.name)}",
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                    "source": "uploaded",
                }
            )
        entries.extend(self.system_subtitle_font_entries())
        return entries

    def system_subtitle_font_entries(self) -> list[dict[str, Any]]:
        return self._observe(lambda: self._system_subtitle_font_entries())

    def _system_subtitle_font_entries(self) -> list[dict[str, Any]]:
        self.execution.checkpoint()
        cache = self.cache
        cached = self._observe(lambda: cache.get("system_fonts", "subtitle-fonts", 24 * 60 * 60)) if cache else None
        if isinstance(cached, list):
            return cached
        roots = self.system_font_roots()
        entries: list[dict[str, Any]] = []
        seen_families: set[str] = set()
        for root in roots:
            self.execution.checkpoint()
            try:
                files = sorted(
                    path for path in root.rglob("*") if path.is_file() and path.suffix.lower() in FONT_EXTENSIONS
                )
            except OSError:
                continue
            for path in files:
                self.execution.checkpoint()
                try:
                    resolved = path.resolve()
                    stat = resolved.stat()
                    resolved.relative_to(root)
                except (OSError, ValueError):
                    continue
                family = _read_sfnt_family_name(resolved) or re.sub(r"[_\-]+", " ", resolved.stem).strip()
                family_key = family.lower()
                if not family or family_key in seen_families:
                    continue
                seen_families.add(family_key)
                font_id = hashlib.sha256(str(resolved).encode("utf-8", "surrogateescape")).hexdigest()[:24]
                entries.append(
                    {
                        "id": font_id,
                        "name": resolved.name,
                        "family": family,
                        "format": resolved.suffix.lower().lstrip("."),
                        "url": f"/api/subtitle-fonts/system?id={font_id}",
                        "size": stat.st_size,
                        "mtime": stat.st_mtime,
                        "source": "system",
                    }
                )
        entries.sort(key=lambda item: (str(item.get("family") or "").lower(), str(item.get("name") or "").lower()))
        if cache:
            self._observe(lambda: self.execution.commit(lambda: cache.set("system_fonts", "subtitle-fonts", entries)))
        return entries

    def resolve_system_font_path(self, font_id: str) -> Path:
        return self._observe(lambda: self._resolve_system_font_path(font_id))

    def _resolve_system_font_path(self, font_id: str) -> Path:
        self.execution.checkpoint()
        wanted = str(font_id or "").strip().lower()
        if not re.fullmatch(r"[a-f0-9]{24}", wanted):
            raise ValueError("invalid font id")
        for root in self.system_font_roots():
            self.execution.checkpoint()
            try:
                files = root.rglob("*")
            except OSError:
                continue
            for path in files:
                self.execution.checkpoint()
                try:
                    if not path.is_file() or path.suffix.lower() not in FONT_EXTENSIONS:
                        continue
                    resolved = path.resolve()
                    resolved.relative_to(root)
                except (OSError, ValueError):
                    continue
                if hashlib.sha256(str(resolved).encode("utf-8", "surrogateescape")).hexdigest()[:24] == wanted:
                    return resolved
        raise FileNotFoundError("system font not found")

    def _read_font_upload(self, content_length: int, max_size: int, stream: Any) -> bytes:
        self.execution.checkpoint()
        if content_length <= 0:
            raise ValueError("font file is empty")
        if content_length > max_size:
            raise ValueError("font upload is too large")
        data = self._observe(lambda: stream.read(content_length))
        if len(data) != content_length:
            raise ValueError("font upload interrupted")
        return cast(bytes, data)

    def _write_uploaded_font(self, filename: str, data: bytes, conflict: str, result: dict[str, Any]) -> Path | None:
        self.execution.checkpoint()
        if not data:
            raise ValueError("font file is empty")
        if len(data) > 30 * 1024 * 1024:
            raise ValueError("font file is too large")
        target = font_target(self.settings, filename)
        existed = target.exists()
        if existed:
            if conflict == "error":
                result.setdefault("duplicates", []).append(target.name)
                return None
            if conflict == "keep":
                result.setdefault("skipped", []).append(target.name)
                return None
            if conflict != "replace":
                raise ValueError("invalid font conflict policy")
        tmp = unique_temp_path(target, target.suffix)
        try:
            self._observe(lambda: tmp.write_bytes(data))

            def publish() -> None:
                tmp.replace(target)

            self._observe(lambda: self.execution.commit(publish))
        except Exception:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
            raise
        result.setdefault("replaced" if existed else "imported", []).append(target.name)
        return target

    def upload_subtitle_font_payload(
        self, filename: str, content_length: int, stream: Any, conflict: str = "error"
    ) -> dict[str, Any]:
        return self._observe(lambda: self._upload_subtitle_font_payload(filename, content_length, stream, conflict))

    def _upload_subtitle_font_payload(
        self, filename: str, content_length: int, stream: Any, conflict: str = "error"
    ) -> dict[str, Any]:
        self.execution.checkpoint()
        conflict = str(conflict or "error").strip().lower()
        if conflict not in {"error", "replace", "keep"}:
            raise ValueError("invalid font conflict policy")
        filename = safe_basename(filename)
        suffix = Path(filename).suffix.lower()
        if suffix not in FONT_EXTENSIONS and suffix not in FONT_ARCHIVE_EXTENSIONS:
            raise ValueError("unsupported font upload format")

        max_size = 200 * 1024 * 1024 if suffix in FONT_ARCHIVE_EXTENSIONS else 30 * 1024 * 1024
        data = self._read_font_upload(content_length, max_size, stream)
        result: dict[str, Any] = {"imported": [], "replaced": [], "skipped": [], "duplicates": []}
        selected_target: Path | None = None

        if suffix in FONT_ARCHIVE_EXTENSIONS:
            safe_font_archive_name(filename)
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    infos = [
                        info
                        for info in archive.infolist()
                        if not info.is_dir() and Path(safe_basename(info.filename)).suffix.lower() in FONT_EXTENSIONS
                    ]
                    if not infos:
                        raise ValueError("font archive contains no supported font files")
                    total_uncompressed = sum(max(0, info.file_size) for info in infos)
                    if total_uncompressed > 200 * 1024 * 1024:
                        raise ValueError("font archive is too large after extraction")
                    if any(info.file_size > 30 * 1024 * 1024 for info in infos):
                        raise ValueError("one font file in archive is too large")
                    duplicates = [
                        font_target(self.settings, safe_basename(info.filename)).name
                        for info in infos
                        if font_target(self.settings, safe_basename(info.filename)).exists()
                    ]
                    if duplicates and conflict == "error":
                        raise FontConflictError(duplicates)
                    seen_targets: set[str] = set()
                    for info in infos:
                        self.execution.checkpoint()
                        member_name = safe_basename(info.filename)
                        target_name = font_target(self.settings, member_name).name
                        if target_name in seen_targets:
                            result["skipped"].append(target_name)
                            continue
                        seen_targets.add(target_name)
                        with archive.open(info) as handle:
                            member_data = self._observe(handle.read)
                            target = self._write_uploaded_font(member_name, member_data, conflict, result)
                            selected_target = target or selected_target
            except zipfile.BadZipFile as exc:
                raise ValueError("invalid font archive") from exc
        else:
            target = self._write_uploaded_font(filename, data, conflict, result)
            if result["duplicates"] and conflict == "error":
                raise FontConflictError(result["duplicates"])
            selected_target = target

        if selected_target:
            family = selected_target.stem
            self._observe(lambda: self.execution.commit(lambda: self._select_family(family)))
        fonts = self.subtitle_font_entries()
        selected_font = next(
            (item for item in fonts if selected_target and item.get("name") == selected_target.name), None
        )
        return {
            "ok": True,
            "font": selected_font,
            "fonts": fonts,
            "imported": len(result["imported"]),
            "replaced": len(result["replaced"]),
            "skipped": len(result["skipped"]),
            "duplicates": sorted(set(result["duplicates"])),
            "imported_names": result["imported"],
            "replaced_names": result["replaced"],
            "skipped_names": result["skipped"],
        }
