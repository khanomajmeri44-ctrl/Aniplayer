"""取回入库预处理: 落盘目录名清洗 + 整 franchise 合集的确定性拆分。

网盘/BT 取回的目录名常是发布组原样命名("[VCB-Studio] Sora no Otoshimono"),
且整 franchise 混在一个目录(一期+二期+剧场版+NCOP/NCED)。直接落媒体根会:
① 目录名带组名标签(标题清洗层已兜底, 这里再清洗一层保目录名干净);
② 合集被扫描器建成单个条目——一个条目只能绑一个作品, 永远显示不出
「N 季 + M 剧场版」(2026-10-14 生产实锤: 108 个文件全挂一张卡)。

split_franchise_folder 按「作品签名」确定性聚类: 文件名剥发布标签后,
剥掉前缀剧场版标记与尾部续作标记(II/f/Final/...)得到词干, (词干, 续作
标记) 为组键; ≥2 组且每组有正片时, 把各组提升为媒体根下的独立作品目录。
规则刻意保守: 剥不出多组、词干过短、单文件目录一律保持原样, 由刮削确认
流程兜底。零删除: 只做同文件系统 mv, 失败保持原状。
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..capabilities.netdisk import NetdiskDirectoryAccess
from ..persistence.exclusive import rename_exclusive
from ..rules.media_formats import VIDEO_EXTENSIONS, video_extension
from .fetch_relocations import (
    directory_identity,
    fetch_identity,
    find_fetch_move,
    matches_fetch_target,
    open_checked_directory,
    publish_fetch_target,
    record_fetch_move,
    require_directory,
)
from .netdisk_storage import netdisk_path

LOG = logging.getLogger("uvicorn.error.fetch_intake")

_TAG_BRACKETS = re.compile(r"[\[【(（][^\]】)）]*[\]】)）]")
_MOVIE_HEAD = re.compile(r"^\s*(?:Gekijouban|劇場版|剧场版|The\s+Movie)\s*", re.IGNORECASE)
_EPISODE_TAIL = re.compile(r"\s*[-–—_.]?\s*(?:第?\s*\d{1,3}(?:\.\d+)?\s*(?:话|話|集)?|SP\s*\d+|OVA\s*\d+|NC(?:OP|ED)\s*\d*|Menu.*|CM\s*\d+|Preview.*|Vol\.\s*\d+.*)\s*$", re.IGNORECASE)
_SEQUEL_TAIL = re.compile(
    r"\s+(?:II|III|IV|2nd|Second|Third|Final|Forte|F|S\d{1,2}|Season\s*\d{1,2}|第[一二三四五六七八九十\d]{1,3}[季期])$",
    re.IGNORECASE,
)


def normalize_fetch_title(title: str) -> str:
    """取回落盘目录名: 剥组名/技术标签; 清洗失败回退原名清洗。"""
    from .media_library import clean_media_folder_title

    raw = str(title or "")
    stem = Path(raw).stem if video_extension(Path(raw)) in VIDEO_EXTENSIONS else raw
    from ..rules.movie_release import movie_folder

    cleaned = movie_folder(stem, clean_media_folder_title(stem))
    for candidate in (cleaned, raw):
        name = re.sub(r'[\\/:*?"<>|]', " ", candidate).strip(" ._-")
        if name:
            return name
    return "netdisk-fetch"


def _work_signature(filename: str) -> tuple[str, str]:
    """(词干, 续作标记) 作品签名; 无法剥离词干的文件返回 ("", "")。"""
    stem = Path(filename).stem
    stem = _TAG_BRACKETS.sub(" ", stem)
    stem = _MOVIE_HEAD.sub(" ", stem)
    marker = ""
    sequel = _SEQUEL_TAIL.search(stem)
    if sequel:
        marker = sequel.group(0).strip()
        stem = stem[: sequel.start()]
    stem = _EPISODE_TAIL.sub("", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" .-_")
    return stem, marker


def _move_owned_file(
    source: Path, destination: Path, identity: list[int],
    source_directory: tuple[int, int], destination_directory: tuple[int, int],
) -> None:
    with (
        open_checked_directory(source.parent, source_directory) as source_fd,
        open_checked_directory(destination.parent, destination_directory) as destination_fd,
    ):
        current = os.stat(source.name, dir_fd=source_fd, follow_symlinks=False)
        if fetch_identity(current) != identity:
            raise ValueError("合集文件在移动前已经改变")
        rename_exclusive(source, destination, directory_fds=(source_fd, destination_fd))


def _rollback_moved_files(
    root: Path, root_identity: tuple[int, int], folder: Path, folder_identity: tuple[int, int],
    moved_files: list[tuple[Path, Path, list[int]]], target_identities: dict[Path, tuple[int, int]],
    created_targets: list[Path], directory: NetdiskDirectoryAccess | None,
) -> bool:
    """Only return files to the original directory, with both names verified."""
    restored = True
    for source, destination, identity in reversed(moved_files):
        try:
            require_directory(root, root_identity)
            require_directory(folder, folder_identity)
            _move_owned_file(destination, source, identity, target_identities[destination.parent], folder_identity)
            require_directory(folder, folder_identity)
            if fetch_identity(source.lstat()) != identity:
                restored = False
        except (OSError, ValueError):
            restored = False
    for target in reversed(created_targets):
        with contextlib.suppress(OSError, ValueError):
            require_directory(root, root_identity)
            _remove_empty_folder(target, target_identities[target], directory)
    return restored


def _remove_empty_folder(
    path: Path, identity: tuple[int, int], directory: NetdiskDirectoryAccess | None,
) -> None:
    with netdisk_path(path, directory) as pinned:
        require_directory(pinned, identity)
        pinned.rmdir()


def split_franchise_folder(
    fetch_root: str, output_dir: str, *, owned_files: Mapping[Path, list[int]] | None = None,
    checkpoint: Callable[[], None] | None = None, directory: NetdiskDirectoryAccess | None = None,
) -> dict[str, Any]:
    """若 output_dir 是多作品合集, 把各组提升为 fetch_root 下的独立目录。

    返回 {"split": bool, "groups": [{"name", "files"}...], "reason": str}。
    拆分失败时尝试回滚。无法安全回滚时报告原因。
    """
    root = Path(fetch_root)
    folder = Path(output_dir)
    try:
        if folder.is_symlink():
            return {"split": False, "reason": "取回目录是符号链接"}
        root = root.resolve(strict=True)
        folder = folder.resolve(strict=True)
        if folder == root or not folder.is_relative_to(root):
            return {"split": False, "reason": "取回目录不属于指定媒体根"}
        root_identity = directory_identity(root, directory=directory)
        folder_identity = directory_identity(folder, directory=directory)
        entries = sorted(folder.iterdir())
        if any(path.is_symlink() or not path.is_file() for path in entries):
            return {"split": False, "reason": "存在子目录、符号链接或特殊文件，保留合集原状"}
        identities = {path: fetch_identity(path.lstat()) for path in entries}
        previous_moves: dict[Path, Path] = {}
        if owned_files is not None:
            if any(owned_files.get(path) != identity for path, identity in identities.items()):
                return {"split": False, "reason": "目录有其他来源或已改变的文件，保留原状"}
            for path, identity in owned_files.items():
                if path.parent != folder or path in identities:
                    continue
                destination = find_fetch_move(path, identity, directory=directory)
                if destination is None:
                    return {"split": False, "reason": "合集文件已缺失，保留剩余文件原状"}
                previous_moves[path] = destination
                identities[path] = identity
        entries = sorted([*entries, *previous_moves])
    except (OSError, ValueError) as exc:
        return {"split": False, "reason": f"目录不可读: {type(exc).__name__}"}
    if not entries:
        return {"split": False, "reason": "目录为空"}

    groups: dict[tuple[str, str], list[Path]] = {}
    for path in entries:
        stem, marker = _work_signature(path.name)
        if not stem:
            # 清洗不出词干(纯标签文件等): 不拆, 保持整包交给人工。
            return {"split": False, "reason": f"存在无法归组文件: {path.name[:40]}"}
        groups.setdefault((stem, marker), []).append(path)

    if len(groups) < 2:
        return {"split": False, "reason": "单一作品目录"}
    if any(len(stem) < 3 for (stem, _marker) in groups):
        return {"split": False, "reason": "存在过短词干, 保守不拆"}
    videos_per_group = {
        key: sum(1 for p in paths if video_extension(p) in VIDEO_EXTENSIONS)
        for key, paths in groups.items()
    }
    if not all(count >= 1 for count in videos_per_group.values()):
        return {"split": False, "reason": "存在无视频文件的作品组"}

    moved: list[dict[str, Any]] = []
    moved_files: list[tuple[Path, Path, list[int]]] = []
    target_identities: dict[Path, tuple[int, int]] = {}
    created_targets: list[Path] = []
    try:
        for (stem, marker), paths in sorted(groups.items()):
            group_name = normalize_fetch_title(f"{stem} {marker}".strip())
            if not group_name or len(group_name) < 3:
                raise ValueError(f"组目录名无效: {stem!r}")
            if group_name == folder.name:
                # 与原目录同名的组(通常是正作): 原地保留, 只移走其他组。
                moved.append({"name": group_name, "files": len(paths), "kept_in_place": True})
                continue
            target = root / group_name
            if checkpoint is not None:
                checkpoint()
            require_directory(root, root_identity)
            require_directory(folder, folder_identity)
            recovered = {previous_moves[path]: identities[path] for path in paths if path in previous_moves}
            if any(path.parent != target for path in recovered):
                raise ValueError("合集迁移记录与分组目标不一致")
            if target.exists():
                target_identity = directory_identity(target, directory=directory)
                if owned_files is None or set(target.iterdir()) != recovered.keys():
                    raise ValueError(f"目标目录已存在: {target.name}")
                if any(fetch_identity(path.lstat()) != identity for path, identity in recovered.items()):
                    raise ValueError("合集目标目录内的文件在重试前已改变")
                if (not matches_fetch_target(folder, target, folder_identity, target_identity, directory=directory)
                        and not recovered):
                    raise ValueError(f"无法确认目标目录属于本次拆分: {target.name}")
                target_identities[target] = target_identity
            else:
                if recovered:
                    raise ValueError("已拆分的合集目录已缺失")
                target_identities[target] = publish_fetch_target(
                    folder, target, folder_identity, root_identity, checkpoint, directory=directory,
                )
                created_targets.append(target)
            for path in paths:
                if path in previous_moves:
                    continue
                if checkpoint is not None:
                    checkpoint()
                destination = target / path.name
                identity = identities[path]
                require_directory(root, root_identity)
                require_directory(folder, folder_identity)
                if folder.parent == root:
                    record_fetch_move(path, destination, identity, directory=directory)
                if checkpoint is not None:
                    checkpoint()
                require_directory(root, root_identity)
                require_directory(folder, folder_identity)
                _move_owned_file(path, destination, identity, folder_identity, target_identities[target])
                moved_files.append((path, destination, identity))
                require_directory(root, root_identity)
                require_directory(folder, folder_identity)
                require_directory(target, target_identities[target])
                if fetch_identity(destination.lstat()) != identity:
                    raise ValueError("合集文件在移动后身份不一致")
            moved.append({"name": group_name, "files": len(paths)})
        # 原目录保留(同名组原地)时 rmdir 会失败——那不是残留垃圾。
        require_directory(root, root_identity)
        require_directory(folder, folder_identity)
        with contextlib.suppress(OSError):
            _remove_empty_folder(folder, folder_identity, directory)
    except InterruptedError:
        # A revoked worker must leave the recorded moves for its successor.
        raise
    except Exception as exc:
        restored = _rollback_moved_files(
            root, root_identity, folder, folder_identity, moved_files, target_identities, created_targets, directory,
        )
        LOG.warning("fetch intake split aborted (rolled_back=%s): %s", restored, exc)
        reason = f"拆分中止({type(exc).__name__})"
        reason += "，已回滚原状" if restored else "，部分文件未回滚，请检查"
        return {"split": False, "reason": reason, "moved": moved, "rolled_back": restored}

    LOG.info("fetch intake split franchise into %d works: %s", len(moved), [g["name"] for g in moved])
    return {"split": True, "groups": moved}



def finish_fetch_intake(
    root: str, output_dir: str, files: list[str], checkpoint: Callable[[], None],
    *, receipts: Mapping[str, list[int]], directory: NetdiskDirectoryAccess | None = None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Report only the original batch files, including verified prior moves."""
    media_root = Path(root).resolve()
    root_identity: tuple[int, int] | None = None
    owned_files: dict[Path, list[int]] = {}
    for file in files:
        path = Path(file)
        path = path.parent.resolve() / path.name
        if not path.is_relative_to(media_root):
            raise ValueError("网盘取回文件不属于指定媒体根")
        if root_identity is None:
            root_identity = directory_identity(media_root, directory=directory)
        if file not in receipts:
            raise ValueError("网盘取回文件缺少可验证的完成记录")
        owned_files[path] = receipts[file]

    intake = split_franchise_folder(root, output_dir, owned_files=owned_files, checkpoint=checkpoint, directory=directory)
    checkpoint()
    if root_identity is not None and directory_identity(media_root, directory=directory) != root_identity:
        raise ValueError("网盘取回文件的媒体根在入库时已改变")
    landed: list[str] = []
    for path, identity in owned_files.items():
        if path.parent.resolve() != path.parent:
            raise ValueError("网盘取回文件的目录在入库时已改变，已保留现场")
        with contextlib.suppress(FileNotFoundError), netdisk_path(path, directory) as pinned:
            try:
                actual = fetch_identity(pinned.lstat())
            except ValueError:
                actual = None
            if actual == identity:
                landed.append(str(path))
                continue
        moved = find_fetch_move(path, identity, directory=directory)
        if moved is None:
            raise ValueError("网盘取回文件在入库时已改变，已保留现场")
        landed.append(str(moved))
    directories = sorted({str(Path(file).parent) for file in landed})
    return intake, landed, directories
