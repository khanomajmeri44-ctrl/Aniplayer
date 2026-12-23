"""qB non-ASCII path aliases: rules are distinct from explicit mount I/O."""
from __future__ import annotations

import errno
import hashlib
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..rules.paths import (
    QB_ALIAS_DIRNAME,
    DownloadPaths,
    download_container_root,
    ensure_under_download_root,
    host_path_from_container,
)
from ..rules.torrent_deletion import qb_media_path

T = TypeVar("T")


def path_samefile(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except Exception:
        try:
            return left.resolve() == right.resolve()
        except Exception:
            return False


def can_bind_mount() -> bool:
    geteuid = getattr(os, 'geteuid', None)
    return bool(callable(geteuid) and geteuid() == 0)


def bind_mount_alias(host_target: Path, alias_path: Path) -> bool:
    if not can_bind_mount():
        return False
    try:
        alias_path.mkdir(parents=True, exist_ok=True)
        subprocess.run(['mount', '--bind', str(host_target), str(alias_path)], check=True)
    except (OSError, subprocess.CalledProcessError):
        return False
    return path_samefile(alias_path, host_target)


class QbPathAliases:
    def __init__(self, configuration: DownloadPaths, *,
                 mount: Callable[[Path, Path], bool] = bind_mount_alias,
                 execution: ExecutionControl | None = None):
        self.configuration = configuration
        self.mount = mount
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _mutate(self, callback: Callable[[], T]) -> T:
        # Filesystem operations may wait on storage; do not hold a job-store
        # transaction across that I/O. Stop before and after each operation.
        self.execution.checkpoint()
        result = callback()
        self.execution.checkpoint()
        return result

    def resolve(self, save_path: str | None) -> str | None:
        self.execution.checkpoint()
        value = (save_path or '').rstrip('/')
        if not value:
            return save_path
        if all(ord(ch) < 128 for ch in value):
            return value
        container = qb_media_path(value)
        root = download_container_root(self.configuration, container) if container is not None else None
        if root is None or root == container:
            return value
        host_target = host_path_from_container(self.configuration, value)
        if not host_target:
            return value
        host_target = ensure_under_download_root(self.configuration, host_target)
        self.execution.checkpoint()
        self._mutate(lambda: host_target.mkdir(parents=True, exist_ok=True))
        slug = 'path-' + hashlib.sha1(value.encode('utf-8', 'surrogatepass')).hexdigest()[:16]
        container_alias = str(root / QB_ALIAS_DIRNAME / slug)
        alias_root = ensure_under_download_root(self.configuration, self.configuration.downloads_host / QB_ALIAS_DIRNAME)
        self._mutate(lambda: alias_root.mkdir(parents=True, exist_ok=True))
        alias_path = alias_root / slug
        if alias_path.exists() or alias_path.is_symlink():
            if path_samefile(alias_path, host_target):
                self._relink_absolute_alias(host_target, alias_path)
                return container_alias
            if alias_path.is_dir() and not alias_path.is_symlink():
                try:
                    empty_alias = not any(alias_path.iterdir())
                except Exception:
                    empty_alias = False
                if empty_alias and self._mutate(lambda: self.mount(host_target, alias_path)):
                    return container_alias
            return value
        try:
            self.execution.checkpoint()
            self._mutate(lambda: os.symlink(
                os.path.relpath(host_target, alias_path.parent), alias_path, target_is_directory=True))
            return container_alias
        except InterruptedError:
            raise
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EACCES}:
                return value
            self.execution.checkpoint()
            if self._mutate(lambda: self.mount(host_target, alias_path)):
                return container_alias
            try:
                if alias_path.is_dir() and not alias_path.is_symlink() and not any(alias_path.iterdir()):
                    self._mutate(alias_path.rmdir)
            except InterruptedError:
                raise
            except Exception:
                pass
            return value

    def _relink_absolute_alias(self, host_target: Path, alias_path: Path) -> None:
        """指向同一目标的绝对符号链接改写为相对目标。

        旧机制写入宿主机绝对路径目标, qB 容器内通常不存在该前缀, 真实 qB 会
        拒绝这个 savepath(生产已发生过, 需手工 setLocation 兜底)。别名与目标
        同在下载树内, 相对目标在任何挂载了这棵树的容器里都能解析。改写失败
        保持原状, 不影响本次返回。
        """
        try:
            if not alias_path.is_symlink():
                return
            if not os.readlink(alias_path).startswith('/'):
                return
        except OSError:
            return

        def _relink() -> None:
            temp_path = alias_path.with_name(f'.{alias_path.name}.rel-{os.getpid()}')
            try:
                if temp_path.exists() or temp_path.is_symlink():
                    return
                os.symlink(os.path.relpath(host_target, alias_path.parent), temp_path, target_is_directory=True)
                os.replace(temp_path, alias_path)
            except OSError:
                try:
                    if temp_path.is_symlink():
                        temp_path.unlink()
                except OSError:
                    pass

        try:
            self._mutate(_relink)
        except InterruptedError:
            raise
        except Exception:
            pass
