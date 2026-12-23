"""App-managed SMB (CIFS) mounts for media roots.

Design notes:
- Credentials never live in unit files (they are world-readable via /proc in
  some setups and show up in `mount` output); they go into a root-owned
  credentials file (mount.cifs `credentials=` option) and app_settings
  services namespace for the service's own re-reads.
- Privileged operations (mount/umount/unit installation) run through one
  root-owned helper script invoked via ``sudo -n``; deployment installs a
  single narrow sudoers line for it. When the service itself runs as root
  (geteuid()==0) the helper is bypassed.
- Mount points are deterministic per root id: /mnt/aniplayer-smb/<root_id>,
  so all existing path logic (canonical_directory, downloader mapping,
  is_trusted_media_path) keeps working unchanged once mounted.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
import threading
from contextlib import suppress
from pathlib import Path
from typing import Any

from ..capabilities.configuration import ConfiguredRuntime
from .smb_mount_status import MountStatus, observe_smb_mount, observe_smb_mounts

LOG = logging.getLogger("ab_monitor.smb_mounts")

SMB_ROOT_DIR = Path("/mnt/aniplayer-smb")
CRED_DIR = Path("/etc/aniplayer")
HELPER_PATH = "/usr/local/lib/aniplayer/smb-mount-helper"

# Deployment installs exactly one sudoers line:
#   mediauser ALL=(root) NOPASSWD: /usr/local/lib/aniplayer/smb-mount-helper
# 安全扫描 2026-10-26 SEC-07: 助手内部自带参数白名单(端点/单元名/凭据
# 路径/vers/来源形态), 使「服务账号沦陷」只能触达受管 SMB 路径, 不再是
# 任意路径的 root 写原语。
HELPER_SCRIPT = r"""#!/bin/bash
# AniPlayer SMB mount helper - narrow root surface for the media-root feature.
# Subcommands: mount | umount | install-units | remove-units | disable-unit | write-cred | rm-cred
set -euo pipefail

guard_endpoint() {
  [[ "${1:-}" =~ ^/mnt/aniplayer-smb/[0-9]+$ ]] || { echo "helper: refusing endpoint: ${1:-}" >&2; exit 2; }
}
guard_unit() {
  [[ "${1:-}" =~ ^mnt-aniplayer(-|\\x2d)smb-[0-9]+$ ]] || { echo "helper: refusing unit name: ${1:-}" >&2; exit 2; }
}
guard_cred() {
  [[ "${1:-}" =~ ^/etc/aniplayer/aniplayer-smb-[0-9]+\.cred$ ]] || { echo "helper: refusing credential path: ${1:-}" >&2; exit 2; }
}
guard_vers() {
  [[ -z "${1:-}" || "${1:-}" =~ ^(auto|[123](\.[01])?)$ ]] || { echo "helper: refusing smb vers: ${1:-}" >&2; exit 2; }
}
guard_source() {
  [[ "${1:-}" =~ ^//[^/[:space:]]+/[^[:space:]]+$ ]] || { echo "helper: refusing mount source: ${1:-}" >&2; exit 2; }
}

case "${1:-}" in
  mount)
    endpoint="$2"; source="$3"; credfile="$4"; vers="$5"
    guard_endpoint "$endpoint"; guard_source "$source"; guard_cred "$credfile"; guard_vers "$vers"
    [ -d "${endpoint%/*}" ] || mkdir -p "${endpoint%/*}"
    [ -d "$endpoint" ] || mkdir -p "$endpoint"
    # 服务以 mediauser 运行, 必须能穿越挂载点父目录(root 下 mkdir 受 umask
    # 影响会变成 700, 曾导致 mediauser 访问被拒)。
    chmod 755 "${endpoint%/*}" "$endpoint"
    opts="credentials=$credfile,iocharset=utf8,uid=$(stat -c %u /home/mediauser),gid=$(stat -c %g /home/mediauser),file_mode=0664,dir_mode=0775,soft,_netdev"
    [ -n "$vers" ] && [ "$vers" != "auto" ] && opts="$opts,vers=$vers"
    exec mount -t cifs -o "$opts" "$source" "$endpoint"
    ;;
  umount)
    guard_endpoint "$2"
    exec umount "$2"
    ;;
  install-units)
    unit="$2"; endpoint="$3"; source="$4"; credfile="$5"; vers="$6"
    guard_unit "$unit"; guard_endpoint "$endpoint"; guard_source "$source"; guard_cred "$credfile"; guard_vers "$vers"
    opts="credentials=$credfile,iocharset=utf8,uid=$(stat -c %u /home/mediauser),gid=$(stat -c %g /home/mediauser),file_mode=0664,dir_mode=0775,soft,_netdev,x-systemd.automount,x-systemd.mount-timeout=30,x-systemd.idle-timeout=0"
    [ -n "$vers" ] && [ "$vers" != "auto" ] && opts="$opts,vers=$vers"
    mkdir -p "${endpoint%/*}" "$endpoint" /etc/aniplayer
    chmod 755 "${endpoint%/*}" "$endpoint"
    cat > "/etc/systemd/system/${unit}.mount" <<UNIT
[Unit]
Description=AniPlayer SMB media root ${endpoint}
After=network-online.target
Wants=network-online.target

[Mount]
What=${source}
Where=${endpoint}
Type=cifs
Options=${opts}

[Install]
WantedBy=multi-user.target
UNIT
    cat > "/etc/systemd/system/${unit}.automount" <<UNIT
[Unit]
Description=Automount AniPlayer SMB media root ${endpoint}

[Automount]
Where=${endpoint}
TimeoutIdleSec=0

[Install]
WantedBy=multi-user.target
UNIT
    chmod 644 "/etc/systemd/system/${unit}.mount" "/etc/systemd/system/${unit}.automount"
    chmod 600 "$credfile"
    # 重试安全: 清掉上次失败遗留的普通挂载(可能叠加两层), 否则 automount
    # 以 "Path is already a mount point" 拒绝启动。
    umount "$endpoint" 2>/dev/null || true
    umount "$endpoint" 2>/dev/null || true
    systemctl daemon-reload
    systemctl enable --now "${unit}.automount"
    systemctl start "${unit}.mount"
    ;;
  remove-units)
    unit="$2"; endpoint="$3"; credfile="${4:-}"
    guard_unit "$unit"; guard_endpoint "$endpoint"
    [ -z "$credfile" ] || guard_cred "$credfile"
    systemctl disable --now "${unit}.automount" 2>/dev/null || true
    if systemctl is-active --quiet "${unit}.automount"; then
      echo "helper: automount is still active" >&2; exit 1
    fi
    if mountpoint -q "$endpoint"; then umount "$endpoint"; fi
    if mountpoint -q "$endpoint"; then
      echo "helper: SMB is still mounted" >&2; exit 1
    fi
    rm -f "/etc/systemd/system/${unit}.mount" "/etc/systemd/system/${unit}.automount"
    if [ -n "$credfile" ]; then rm -f "$credfile"; fi
    systemctl daemon-reload
    ;;
  disable-unit)
    # 只停用并删除单元文件, 不碰挂载点与凭据: 用于清理历史坏名单元残留。
    unit="$2"
    guard_unit "$unit"
    systemctl disable --now "${unit}.automount" 2>/dev/null || true
    rm -f "/etc/systemd/system/${unit}.mount" "/etc/systemd/system/${unit}.automount"
    systemctl daemon-reload
    ;;
  write-cred)
    credfile="$2"
    guard_cred "$credfile"
    mkdir -p /etc/aniplayer
    cat > "$credfile"
    chmod 600 "$credfile"
    ;;
  rm-cred)
    guard_cred "$2"
    rm -f "$2"
    ;;
  *)
    echo "usage: $0 {mount|umount|install-units|remove-units|write-cred|rm-cred} ..." >&2
    exit 2
    ;;
esac
"""


class SmbMountError(RuntimeError):
    pass


def systemd_path_unit(endpoint: str) -> str:
    """systemd-escape --path 的纯 Python 等价: 挂载点路径 -> mount/automount
    单元名主干。systemd 要求 Where= 与单元名严格互推 (systemd-analyze verify:
    "Where= setting doesn't match unit name. Refusing.")——规则是去掉首尾
    '/' 后按 '/' 分段, 段内仅保留 [A-Za-z0-9._] 与反斜杠, 其余字节转
    \\xNN 小写十六进制(连字符也不例外), 段间以 '-' 连接; 根路径为 "-"。
    已与 systemd 259 的 systemd-escape 逐例比对。
    """
    text = str(endpoint or "").strip()
    while text.startswith("/"):
        text = text[1:]
    while text.endswith("/"):
        text = text[:-1]
    if not text:
        return "-"
    parts: list[str] = []
    for segment in text.split("/"):
        out: list[str] = []
        for byte in segment.encode("utf-8"):
            char = chr(byte)
            if (65 <= byte <= 90) or (97 <= byte <= 122) or (48 <= byte <= 57) or char in "._\\":
                out.append(char)
            else:
                out.append(f"\\x{byte:02x}")
        parts.append("".join(out))
    return "-".join(parts)


_SERVER_RE = re.compile(r"^[A-Za-z0-9._-]{1,253}$")
_NAME_RE = re.compile(r"^[^\s/\\\x00-\x1f]{1,128}$")

# smbclient writes auth and negotiation failures to STDOUT (verified against
# Samba 4.23: "session setup failed: NT_STATUS_LOGON_FAILURE" with empty
# stderr), so error classification must read both streams.
_AUTH_REFUSED = (
    "NT_STATUS_LOGON_FAILURE",
    "NT_STATUS_ACCESS_DENIED",
    "NT_STATUS_ACCOUNT_DISABLED",
    "NT_STATUS_PASSWORD_EXPIRED",
    "NT_STATUS_AUTH_LOGON_FAILURE",
    "NT_STATUS_WRONG_PASSWORD",
)
_UNREACHABLE = (
    "NT_STATUS_CONNECTION_REFUSED",
    "NT_STATUS_HOST_UNREACHABLE",
    "NT_STATUS_NETWORK_UNREACHABLE",
    "NT_STATUS_RESOURCE_NAME_NOT_FOUND",
    "NT_STATUS_IO_TIMEOUT",
    "NT_STATUS_VIRTUAL_CIRCUIT_CLOSED",
)
_NEGOTIATION = (
    "protocol negotiation failed",
    "NT_STATUS_INVALID_NETWORK_RESPONSE",
    "NT_STATUS_NOT_SUPPORTED",
)


def _reject_control_chars(value: str, label: str) -> None:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in str(value or "")):
        raise SmbMountError(f"SMB {label}包含换行或控制字符，无法保存为凭据文件，请修改后重试。")


def list_shares(server: str, username: str, password: str, domain: str = "") -> list[dict[str, str]]:
    """Enumerate disk shares of an SMB server via smbclient (no root needed).

    Credentials go through a 0600 temp file (never argv), the server/username
    are validated against a strict charset so they can not be mistaken for
    smbclient options, and enumeration is bounded by a timeout.
    """
    server = str(server or "").strip()
    username = str(username or "").strip()
    if not _SERVER_RE.match(server):
        raise SmbMountError("服务器地址格式无效")
    if not _NAME_RE.match(username):
        raise SmbMountError("SMB 账号格式无效")
    _reject_control_chars(password, "密码")
    _reject_control_chars(domain, "域")
    cred_fd, cred_name = tempfile.mkstemp(prefix="aniplayer-smb-enum-", suffix=".cred")
    try:
        lines = [f"username = {username}"]
        if password := str(password or ""):
            lines.append(f"password = {password}")
        if domain := str(domain or "").strip():
            lines.append(f"domain = {domain}")
        os.write(cred_fd, ("\n".join(lines) + "\n").encode("utf-8"))
        os.close(cred_fd)
        os.chmod(cred_name, 0o600)
        completed = subprocess.run(
            ["smbclient", "-L", f"//{server}/", "-A", cred_name, "-g"],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SmbMountError("获取共享列表超时，请确认服务器地址正确且可达。") from exc
    except FileNotFoundError as exc:
        raise SmbMountError("服务器未安装 smbclient，无法获取共享列表；仍可手动填写共享名。") from exc
    finally:
        with suppress(OSError):
            os.close(cred_fd)
        with suppress(OSError):
            os.unlink(cred_name)
    if completed.returncode != 0:
        combined = f"{completed.stdout or ''}\n{completed.stderr or ''}"
        if any(code in combined for code in _AUTH_REFUSED):
            raise SmbMountError("SMB 账号或密码被拒绝，请检查后重试。")
        if any(code in combined for code in _UNREACHABLE):
            raise SmbMountError("无法连接到 SMB 服务器，请检查地址。")
        if "NT_STATUS_BAD_NETWORK_NAME" in combined:
            raise SmbMountError("服务器拒绝了共享列表请求。")
        if any(marker in combined for marker in _NEGOTIATION):
            raise SmbMountError("SMB 协议协商失败，服务器可能不支持 SMB2 及以上版本。")
        raise SmbMountError("获取共享列表失败，请稍后重试或手动填写共享名。")
    shares: list[dict[str, str]] = []
    seen: set[str] = set()
    for line in (completed.stdout or "").splitlines():
        parts = line.split("|")
        if len(parts) < 2 or parts[0] != "Disk":
            continue
        name = parts[1].strip()
        comment = parts[2].strip() if len(parts) > 2 else ""
        if not name or name.endswith("$") or name in seen:
            continue
        seen.add(name)
        shares.append({"name": name, "comment": comment})
    return shares


class SmbMountManager:
    # 凭据索引的读-改-写必须进程内串行: patch_services 只做 services 键级
    # 合并, 嵌套 map 整体替换——两个 root 并发保存/删除时后写者会丢掉先写者
    # 的条目(凭据文件还在, 设置页记录丢失)。
    _CREDENTIALS_MAP_LOCK = threading.Lock()

    def __init__(self, runtime: ConfiguredRuntime):
        self.runtime = runtime

    # ------------------------------------------------------------- plumbing

    @staticmethod
    def endpoint(root_id: int) -> str:
        return str(SMB_ROOT_DIR / str(int(root_id)))

    @staticmethod
    def unit_name(root_id: int) -> str:
        # systemd 会拒绝 Where= 与单元名不互推的单元(bad unit file setting),
        # 因此名字必须来自挂载点的 systemd 路径转义, 不能手拼。
        return systemd_path_unit(SmbMountManager.endpoint(root_id))

    @staticmethod
    def source(server: str, share: str) -> str:
        return f"//{str(server).strip()}/{str(share).strip().strip('/')}"

    @staticmethod
    def cred_path(root_id: int) -> str:
        return str(CRED_DIR / f"aniplayer-smb-{int(root_id)}.cred")

    def _run(self, args: list[str], *, stdin: bytes | None = None, timeout: int = 60) -> subprocess.CompletedProcess[bytes]:
        # Running as root skips sudo but still goes through the helper: the
        # subcommand vocabulary (write-cred/mount endpoint source credfile ...)
        # belongs to the helper script, not to mount/umount themselves.
        command = [HELPER_PATH, *args] if os.geteuid() == 0 else ["sudo", "-n", HELPER_PATH, *args]
        completed = subprocess.run(
            command,
            input=stdin,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or b"").decode("utf-8", "replace").strip()[:300]
            raise SmbMountError(f"挂载操作失败（{args[0]}）：{detail or completed.returncode}")
        return completed

    # ------------------------------------------------------------ credentials

    def _credentials(self, root_id: int) -> dict[str, str]:
        services = self.runtime.configuration.private_payload().get("services") or {}
        store = services.get("media_smb_credentials") or {}
        value = store.get(str(int(root_id))) or {}
        return value if isinstance(value, dict) else {}

    def save_credentials(self, root_id: int, username: str, password: str, domain: str = "") -> None:
        username = str(username or "").strip()
        domain = str(domain or "").strip()
        if not _NAME_RE.match(username):
            raise SmbMountError("SMB 账号格式无效")
        _reject_control_chars(password, "密码")
        _reject_control_chars(domain, "域")
        lines = [f"username={username}", f"password={password}"]
        if domain:
            lines.insert(0, f"domain={domain}")
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        self._run(["write-cred", self.cred_path(root_id)], stdin=payload)
        # patch_services merges at the services level; the per-root map must be
        # merged here first or another root's credentials would be dropped.
        with SmbMountManager._CREDENTIALS_MAP_LOCK:
            services = self.runtime.configuration.private_payload().get("services") or {}
            store = dict(services.get("media_smb_credentials") or {})
            store[str(int(root_id))] = {"username": username, "domain": domain}
            self.runtime.configuration.patch_services({"media_smb_credentials": store})

    def delete_credentials(self, root_id: int) -> None:
        with SmbMountManager._CREDENTIALS_MAP_LOCK:
            services = self.runtime.configuration.private_payload().get("services") or {}
            store = dict(services.get("media_smb_credentials") or {})
            # Keep the app's record if removing the root-owned file fails.
            self._run(["rm-cred", self.cred_path(root_id)], timeout=30)
            if str(int(root_id)) in store:
                store.pop(str(int(root_id)))
                self.runtime.configuration.patch_services({"media_smb_credentials": store})

    # ----------------------------------------------------------------- status

    def status(self, root: dict[str, Any], *, probe_writable: bool = False) -> dict[str, Any]:
        return self._status_payload(root, observe_smb_mount(root, probe_writable=probe_writable))

    def statuses(self, roots: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        return {
            int(root["id"]): self._status_payload(root, status)
            for root, status in zip(roots, observe_smb_mounts(roots), strict=True)
        }

    def _status_payload(self, root: dict[str, Any], status: MountStatus) -> dict[str, Any]:
        return {
            "mount_type": root.get("mount_type") or "local",
            "endpoint": str(root.get("host_path") or ""),
            "mounted": status.state == "mounted",
            "writable": status.writable,
            "mount_state": status.state,
            "unit": self.unit_name(int(root["id"])) if root.get("mount_type") == "smb" else None,
            "smb_server": root.get("smb_server") or "",
            "smb_share": root.get("smb_share") or "",
        }

    # ------------------------------------------------------------ mount ops

    def mount(self, root: dict[str, Any], *, persist: bool = True) -> dict[str, Any]:
        root_id = int(root["id"])
        creds = self._credentials(root_id)
        if not creds.get("username"):
            raise SmbMountError("缺少 SMB 凭据，请重新保存账号密码")
        vers = str(root.get("smb_vers") or "auto")
        if not persist:
            return self._transient_mount(root, vers)
        # 持久路径不再先打普通挂载: automount 单元要求挂载点未被占用
        # ("Path is already a mount point, refusing start"), 顺序颠倒必然
        # 失败。改为 install-units 内部先清理残留挂载, 再启用 automount 并
        # 由 systemd 立即拉起 .mount——凭据错误同样会在这一步显式失败。
        self.install_units(root)
        return self.status(root, probe_writable=True)

    def _transient_mount(self, root: dict[str, Any], vers: str) -> dict[str, Any]:
        root_id = int(root["id"])
        self._run([
            "mount",
            self.endpoint(root_id),
            self.source(str(root.get("smb_server") or ""), str(root.get("smb_share") or "")),
            self.cred_path(root_id),
            vers,
        ])
        return self.status(root, probe_writable=True)

    def install_units(self, root: dict[str, Any]) -> None:
        root_id = int(root["id"])
        creds = self._credentials(root_id)
        if not creds.get("username"):
            raise SmbMountError("缺少 SMB 凭据，无法安装开机自动挂载")
        self._cleanup_legacy_units(root_id)
        self._run([
            "install-units",
            self.unit_name(root_id),
            self.endpoint(root_id),
            self.source(str(root.get("smb_server") or ""), str(root.get("smb_share") or "")),
            self.cred_path(root_id),
            str(root.get("smb_vers") or "auto"),
        ])

    def _cleanup_legacy_units(self, root_id: int) -> None:
        """移除早期未做路径转义的手拼单元名残留(如 mnt-aniplayer-smb-2.*)。

        它们是 bad-setting 死单元: 只会占着名字与 wants 软链, systemd 拒绝
        启动。清理不触碰挂载与凭据; 旧版 helper 若没有 disable-unit 子命令
        则静默跳过(部署同步 helper 后自然生效)。
        """
        legacy = f"mnt-aniplayer-smb-{root_id}"
        if legacy == self.unit_name(root_id):
            return
        # 旧版 helper 没有 disable-unit 子命令: 清理是尽力而为, 部署同步后生效。
        with suppress(SmbMountError):
            self._run(["disable-unit", legacy], timeout=30)

    def detach_managed_root(self, root: dict[str, Any]) -> None:
        self.unmount(root, remove_units=True, preserve_credentials=True)
        self.delete_credentials(int(root["id"]))

    def unmount(
        self, root: dict[str, Any], *, remove_units: bool = True, preserve_credentials: bool = False
    ) -> None:
        root_id = int(root["id"])
        args = ["umount", self.endpoint(root_id)]
        try:
            self._run(args)
        except SmbMountError as exc:
            if "not mounted" not in str(exc).lower() and "没有挂载" not in str(exc):
                raise
        if remove_units:
            self._run([
                "remove-units",
                self.unit_name(root_id),
                self.endpoint(root_id),
                "" if preserve_credentials else self.cred_path(root_id),
            ])
