from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Any


def _openlist_admin_password_file(settings_path: Path) -> Path:
    """OpenList 管理密码落盘位置: 设置文件同目录 secrets/ 子目录, 0600 权限。"""
    return Path(settings_path).parent / "secrets" / "openlist-admin-password"

def write_openlist_admin_password(settings_path: Path, value: str) -> None:
    target = _openlist_admin_password_file(settings_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f".tmp-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(value)
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)

def read_openlist_admin_password(settings_path: Path) -> str:
    try:
        return _openlist_admin_password_file(settings_path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""

def delete_openlist_admin_password(settings_path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        _openlist_admin_password_file(settings_path).unlink()

def migrate_openlist_admin_password(data: dict[str, Any], settings_path: Path) -> None:
    """存量明文迁移: 设置 payload 里的旧明文密码移入 0600 文件, 只保留 _set 标志。"""
    services = data.get("services")
    if not isinstance(services, dict):
        return
    legacy_password = str(services.get("quark_openlist_admin_password") or "")
    if not legacy_password:
        return
    write_openlist_admin_password(settings_path, legacy_password)
    services.pop("quark_openlist_admin_password", None)
    services["quark_openlist_admin_password_set"] = True


class FileSecretStore:
    def __init__(self, settings_path: Path) -> None:
        self.settings_path = settings_path

    def exists(self) -> bool:
        return _openlist_admin_password_file(self.settings_path).exists()

    def read(self) -> str:
        # Transaction backups must distinguish unreadable from absent credentials.
        return _openlist_admin_password_file(self.settings_path).read_text(encoding="utf-8")

    def write(self, value: str) -> None:
        write_openlist_admin_password(self.settings_path, value)

    def delete(self) -> None:
        delete_openlist_admin_password(self.settings_path)

    def migrate(self, value: dict[str, Any]) -> None:
        migrate_openlist_admin_password(value, self.settings_path)
