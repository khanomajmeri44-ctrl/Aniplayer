"""刮削文件落盘(番剧同目录 sidecar): 按媒体根开关把刮削产物写入番剧文件夹。

开关是每个媒体根一列(media_roots.scrape_sidecar, 默认关=只存应用内)。开启后, 
刮削/手动元数据落库成功时在本模块写两个标准 sidecar 文件: 
- ``tvshow.nfo``: Kodi/Jellyfin/Emby 兼容的条目级 NFO(含 bangumi/tmdb/imdb id, 
  本应用自己的 ``_nfo_hints`` 读取器可直接读回); 
- ``poster.<ext>``: 封面图(优先复用应用内已有的手动封面文件, 否则经共享图片
  服务按可信用途抓取远端海报)。
写入失败只记日志, 绝不影响刮削主流程。应用内存储(DB + static/)始终保留, 
本模块是叠加行为, 不是迁移。
"""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import stat
import xml.sax.saxutils as saxutils
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path
from typing import Any

from ..catalog.nfo_hints import mark_nfo_export
from ..file_identity import FileVersion, media_file_version
from ..persistence.files import atomic_write_bytes
from ..uploads.mount_writes import UploadDirectories
from .smb_mounts import SMB_ROOT_DIR

LOG = logging.getLogger("ab_monitor.media.sidecar")

POSTER_EXT_BY_TYPE = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
POSTER_MAGIC = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG", ".png"),
    (b"RIFF", ".webp"),
)


def sidecar_enabled(root: Any) -> bool:
    return bool((root or {}).get("scrape_sidecar"))


def item_sidecar_dir(root: Any, item: Any) -> Path:
    """条目文件夹 = 媒体根 host_path + 条目相对路径(SMB 根经挂载点同样适用)。"""
    root_dir = Path(str((root or {}).get("host_path") or ""))
    relative = str((item or {}).get("relative_path") or "").strip("/")
    return root_dir / relative if relative else root_dir


def _constrain_sidecar_dir(root: Any, directory: Path) -> Path:
    """resolve 后复验落盘目录在媒体根内, 并拒绝符号链接目录。

    安全审查 2026-11-05 P2: 本模块是全仓唯一未经 ensure_under_* 的落盘点。
    relative_path 持久化在 DB 且扫描 rglob 会跟随目录符号链接, 播放侧
    (playback/sources.py)有 resolve 复验而 sidecar 写入此前没有——媒体根
    内的符号链接目录或被污染的 relative_path 会把 tvshow.nfo/poster 写出
    根外。
    """
    raw_root = str((root or {}).get("host_path") or "").strip()
    if not raw_root:
        raise ValueError("媒体根缺少 host_path，拒绝写刮削 sidecar")
    root_path = Path(raw_root)
    if not root_path.is_absolute() or root_path.is_symlink():
        raise ValueError("sidecar 媒体根不是绝对目录或已被重定向")
    root_dir = root_path.resolve(strict=False)
    if directory.is_symlink():
        raise ValueError("sidecar 落盘目录是符号链接，拒绝写入")
    resolved = directory.resolve(strict=False)
    try:
        resolved.relative_to(root_dir)
    except ValueError as exc:
        raise ValueError("sidecar 落盘目录越出媒体根") from exc
    return directory


class _SidecarDirectory:
    """Keep one export on the same library directory across artwork downloads."""

    def __init__(self, root: dict[str, Any], item: Any, check_scope: Callable[[], None] | None):
        self.root = root
        self.path = item_sidecar_dir(root, item)
        self.check_scope = check_scope
        self.smb = root.get("mount_type") == "smb"
        self.mounts = UploadDirectories(lambda: [root] if self.smb else [], None, SMB_ROOT_DIR)
        self.identity: os.stat_result | None = None

    @contextmanager
    def pin(self, *, prepare: bool = False, check_scope: bool = True) -> Iterator[Path]:
        if check_scope and self.check_scope is not None:
            self.check_scope()
        if self.smb:
            host = Path(str(self.root.get("host_path") or ""))
            if not host.is_absolute() or not self.path.is_relative_to(host):
                raise ValueError("sidecar 落盘目录越出 SMB 媒体根")
        else:
            _constrain_sidecar_dir(self.root, self.path)
        # A sidecar for an indexed SMB folder must not recreate a missing show
        # directory. Local exports preserve the historical folder-creation behavior.
        with self.mounts.directory(self.path, prepare and not self.smb, 0o755) as pinned:
            current = pinned.stat() if pinned != self.path else self.path.lstat()
            if not stat.S_ISDIR(current.st_mode) or (
                self.identity is not None and not os.path.samestat(current, self.identity)
            ):
                raise ValueError("sidecar 落盘目录已变化")
            self.identity = current
            yield pinned

    def verify(self, *, check_scope: bool = True) -> None:
        with self.pin(check_scope=check_scope):
            pass


def build_tvshow_nfo(item: Any, metadata: Any) -> str:
    """构造条目级 NFO。id 同时给 <uniqueid type=...> 与传统 <bangumiid>/<tmdbid>
    标量以兼容支持不同字段的读取器。"""
    metadata = metadata if isinstance(metadata, dict) else {}
    rating = metadata.get("rating") if isinstance(metadata.get("rating"), dict) else {}

    def esc(value: Any) -> str:
        return saxutils.escape(str(value)) if value is not None else ""

    lines = ["<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>", "<tvshow>"]
    lines.append(f"  <title>{esc(item.get('title'))}</title>")
    if item.get("original_title"):
        lines.append(f"  <originaltitle>{esc(item.get('original_title'))}</originaltitle>")
    if item.get("year"):
        lines.append(f"  <year>{esc(item.get('year'))}</year>")
    if item.get("season"):
        lines.append(f"  <season>{esc(item.get('season'))}</season>")
    plot = str(metadata.get("summary") or "").strip()
    if plot:
        lines.append(f"  <plot>{esc(plot[:4000])}</plot>")
    bangumi_id = item.get("bangumi_subject_id")
    if bangumi_id:
        lines.append(f'  <uniqueid type="bangumi" default="true">{esc(bangumi_id)}</uniqueid>')
        lines.append(f"  <bangumiid>{esc(bangumi_id)}</bangumiid>")
    tmdb_id = item.get("tmdb_id")
    if tmdb_id:
        media_type = str(item.get("tmdb_media_type") or "tv")
        lines.append(f'  <uniqueid type="tmdb">{esc(tmdb_id)}</uniqueid>')
        lines.append(f"  <tmdbid>{esc(tmdb_id)}</tmdbid>")
        lines.append(f"  <tmdbtype>{esc('movie' if media_type == 'movie' else 'tv')}</tmdbtype>")
    imdb_id = item.get("imdb_id")
    if imdb_id:
        lines.append(f'  <uniqueid type="imdb">{esc(imdb_id)}</uniqueid>')
    score = rating.get("score")
    if score is not None:
        lines.append("  <ratings>")
        lines.append('    <rating name="bangumi" default="true" max="10">')
        lines.append(f"      <value>{esc(score)}</value>")
        votes = rating.get("total")
        if votes:
            lines.append(f"      <votes>{esc(votes)}</votes>")
        lines.append("    </rating>")
        lines.append("  </ratings>")
    lines.append("</tvshow>")
    return "\n".join(lines) + "\n"


def detect_image_ext(content: bytes, content_type: str = "") -> str:
    if content.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if content.startswith(b"\x89PNG"):
        return ".png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    return POSTER_EXT_BY_TYPE.get((content_type or "").lower().split(";")[0].strip(), "")


def write_sidecar(
    item: Any,
    root: Any,
    metadata: Any,
    *,
    static_dir: Path,
    fetch_poster: Callable[[str], tuple[bytes, str] | None] | None = None,
    check_scope: Callable[[], None] | None = None,
    create_directory: bool = True,
) -> dict[str, Any]:
    """向番剧目录写入 tvshow.nfo + poster。返回写入报告, 异常折叠进 result。

    fetch_poster(url) -> (bytes, content_type) | None 由调用方注入(共享图片
    服务/本地封面文件读取), 本模块不做任何网络请求。
    """
    report: dict[str, Any] = {"nfo": False, "poster": False, "poster_source": "", "errors": []}
    if not sidecar_enabled(root) or not root.get("enabled", True):
        report["skipped"] = "disabled"
        return report
    directory = _SidecarDirectory(root, item, check_scope)
    metadata = metadata if isinstance(metadata, dict) else {}
    owner = str((item or {}).get("library_key") or (item or {}).get("id") or "")
    try:
        with directory.pin(prepare=create_directory) as pinned:
            _publish_sidecar(
                pinned / "tvshow.nfo", mark_nfo_export(build_tvshow_nfo(item, metadata)), owner, directory,
            )
        report["nfo"] = True
    except (SidecarConflict, FileExistsError) as exc:
        report["errors"].append(f"nfo: {type(exc).__name__}: {exc}")
    except (OSError, ValueError) as exc:
        report["errors"].append(f"nfo: {type(exc).__name__}: {exc}")
        LOG.warning("scrape sidecar nfo write failed dir=%s: %s", directory.path, exc)
        return report
    poster = _resolve_poster(item, metadata, static_dir=static_dir, fetch_poster=fetch_poster, report=report)
    if poster is None:
        return report
    content, ext = poster
    try:
        with directory.pin() as pinned:
            _publish_sidecar(pinned / f"poster{ext}", content, owner, directory)
        report["poster"] = True
    except (OSError, ValueError) as exc:
        report["errors"].append(f"poster: {type(exc).__name__}: {exc}")
        LOG.warning("scrape sidecar poster write failed dir=%s: %s", directory.path, exc)
    return report


class SidecarConflict(ValueError):
    """An existing sidecar cannot be attributed to this media item."""


@contextmanager
def _open_regular(path: Path) -> Iterator[BufferedReader]:
    def opener(name: str, flags: int) -> int:
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

    with open(path, "rb", opener=opener) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise SidecarConflict("已保留现有文件，刮削产物不是普通文件")
        yield handle


@dataclass(frozen=True)
class _OwnershipReceipt:
    path: Path
    version: FileVersion

    def discard(self) -> None:
        if media_file_version(self.path.lstat()) == self.version:
            self.path.unlink()


def _sidecar_digest(path: Path, owner_prefix: bytes) -> bytes:
    with _open_regular(path) as handle:
        return hashlib.file_digest(handle, lambda: hashlib.sha256(owner_prefix)).hexdigest().encode("ascii")


def _version_receipt(target: Path, info: os.stat_result) -> Path:
    if not info.st_ino:
        raise SidecarConflict("媒体文件系统无法确认刮削产物的文件身份")
    # A rename can change ctime. A verified SMB remount can change st_dev.
    identity = f"{info.st_ino}:{info.st_size}:{info.st_mtime_ns}"
    key = hashlib.sha256(identity.encode("ascii")).hexdigest()[:24]
    return target.with_name(f".aniplayer-{target.name}.file-{key}.sha256")


def _matching_receipt(path: Path, digest: bytes) -> _OwnershipReceipt | None:
    try:
        with _open_regular(path) as handle:
            version = media_file_version(os.fstat(handle.fileno()))
            if handle.read(65) == digest and media_file_version(os.fstat(handle.fileno())) == version:
                return _OwnershipReceipt(path, version)
    except (FileNotFoundError, SidecarConflict):
        pass
    except OSError as exc:
        if exc.errno != errno.ELOOP:
            raise
    return None


def _confirmed_receipt(target: Path, info: os.stat_result, digest: bytes) -> _OwnershipReceipt:
    legacy = target.with_name(f".aniplayer-{target.name}.sha256")
    for path in (_version_receipt(target, info), legacy):
        receipt = _matching_receipt(path, digest)
        if receipt is not None:
            return receipt
    raise SidecarConflict("已保留现有文件，无法确认由 AniPlayer 写入或文件已变更")


def _publish_sidecar(target: Path, content: bytes, owner: str, directory: _SidecarDirectory) -> None:
    owner_prefix = owner.encode("utf-8") + b"\0"
    digest = hashlib.sha256(owner_prefix)
    digest.update(content)
    receipt_bytes = digest.hexdigest().encode("ascii")
    try:
        existing = target.lstat()
    except FileNotFoundError:
        existing = None

    def check_destination() -> None:
        directory.verify()
        if existing is None:
            return
        latest = target.lstat()
        if not stat.S_ISREG(latest.st_mode) or media_file_version(latest) != media_file_version(existing):
            raise SidecarConflict("已保留现有文件，文件在写入期间发生变化")

    previous_receipt = None
    if existing is not None:
        if not stat.S_ISREG(existing.st_mode):
            raise SidecarConflict("已保留现有文件，无法确认由 AniPlayer 写入")
        current_digest = _sidecar_digest(target, owner_prefix)
        previous_receipt = _confirmed_receipt(target, existing, current_digest)
        if current_digest == receipt_bytes:
            check_destination()
            return

    prepared: tuple[Path, FileVersion] | None = None
    ownership: _OwnershipReceipt | None = None

    def save_ownership(staged: Path) -> None:
        nonlocal prepared, ownership
        info = staged.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise SidecarConflict("刮削产物暂存文件已变更")
        prepared = (staged, media_file_version(info))
        receipt = _version_receipt(target, info)
        # Make recovery durable before publishing. Competing staged files
        # have separate receipts and only the file at the target can claim one.
        atomic_write_bytes(receipt, receipt_bytes, replace_existing=False, before_publish=check_destination)
        ownership = _matching_receipt(receipt, receipt_bytes)
        if ownership is None:
            raise SidecarConflict("刮削产物的归属记录在发布前已变更")

    def check_publication() -> None:
        check_destination()
        assert prepared is not None and ownership is not None
        stage, version = prepared
        if media_file_version(stage.lstat()) != version:
            raise SidecarConflict("刮削产物暂存文件已变更")
        if media_file_version(ownership.path.lstat()) != ownership.version:
            raise SidecarConflict("刮削产物的归属记录在发布前已变更")

    def owns_visible_file(receipt: _OwnershipReceipt) -> bool:
        try:
            info = target.lstat()
        except FileNotFoundError:
            return False
        return stat.S_ISREG(info.st_mode) and _version_receipt(target, info) == receipt.path

    try:
        atomic_write_bytes(
            target, content, replace_existing=existing is not None, before_publish=check_publication,
            prepare_publication=save_ownership,
        )
    except (OSError, ValueError):
        # A failed fsync can follow a successful rename. Retain proof when
        # the published file still has this stage's identity.
        if ownership is not None:
            with suppress(OSError, ValueError):
                directory.verify(check_scope=False)
                if not owns_visible_file(ownership):
                    ownership.discard()
        raise

    if previous_receipt is not None and ownership is not None:
        with suppress(OSError, ValueError):
            directory.verify(check_scope=False)
            if owns_visible_file(ownership):
                previous_receipt.discard()


def _resolve_poster(
    item: Any,
    metadata: Any,
    *,
    static_dir: Path,
    fetch_poster: Callable[[str], tuple[bytes, str] | None] | None,
    report: dict[str, Any],
) -> tuple[bytes, str] | None:
    """封面来源优先级: 应用内手动封面文件 → 远端海报 URL(经注入的取图器)。"""
    manual = metadata.get("manual") if isinstance(metadata.get("manual"), dict) else {}
    manual_cover = str(manual.get("cover") or "").strip()
    if manual_cover.startswith("/static/media-covers/"):
        covers_root = (static_dir / "media-covers").resolve()
        path = (static_dir / "media-covers" / Path(manual_cover).name).resolve()
        try:
            path.relative_to(covers_root)
        except ValueError:
            return None
        if path.is_file():
            content = path.read_bytes()
            ext = detect_image_ext(content, "")
            if ext:
                report["poster_source"] = "manual-cover"
                return content, ext
    cover_url = manual_cover if manual_cover.startswith(("http://", "https://")) else ""
    images = metadata.get("images") if isinstance(metadata.get("images"), dict) else {}
    if not cover_url:
        for key in ("large", "common", "medium", "poster"):
            value = str(images.get(key) or "").strip()
            if value:
                cover_url = value
                break
    if not cover_url or fetch_poster is None:
        return None
    try:
        fetched = fetch_poster(cover_url)
    except Exception as exc:
        report["errors"].append(f"poster-fetch: {type(exc).__name__}: {exc}")
        return None
    if not fetched:
        return None
    content, _content_type = fetched
    ext = detect_image_ext(content)
    if not ext:
        report["errors"].append("poster-fetch: unsupported image type")
        return None
    report["poster_source"] = "remote"
    return content, ext
