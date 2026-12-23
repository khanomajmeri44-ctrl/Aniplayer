"""Compare configured SMB shares without querying the network."""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path, PurePosixPath

SMB_FILESYSTEMS = frozenset({"cifs", "smb3", "smbfs"})


@dataclass(frozen=True, slots=True)
class LinuxMount:
    mount_id: str
    filesystem: str
    source: str
    mount_root: str


def read_linux_mount_table() -> dict[str, LinuxMount] | None:
    try:
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    mounts: dict[str, LinuxMount] = {}
    for line in lines:
        fields = line.split()
        try:
            separator = fields.index("-", 6)
            path = _unescape_mount_field(fields[4])
            mount = LinuxMount(fields[0], fields[separator + 1], fields[separator + 2], fields[3])
        except (ValueError, IndexError):
            continue
        mounts[path] = mount
    return mounts


@dataclass(frozen=True, slots=True)
class SmbLocation:
    server: str
    share: str
    directory: PurePosixPath

    @classmethod
    def from_fields(cls, server: str, share: str) -> SmbLocation | None:
        hostname = server.strip().rstrip(".")
        components = PurePosixPath(share.strip().replace("\\", "/").strip("/")).parts
        if not hostname or not components:
            return None
        ip_literal = hostname[1:-1] if hostname.startswith("[") and hostname.endswith("]") else hostname
        try:
            hostname = ip_address(ip_literal).compressed
        except ValueError:
            hostname = hostname.casefold()
        # SMB share names are case-insensitive. Directory names may be case-sensitive.
        directory = PurePosixPath(posixpath.normpath("/" + "/".join(components[1:])))
        return cls(hostname, components[0].casefold(), directory)

    def overlaps(self, other: SmbLocation) -> bool:
        return self.server == other.server and self.share == other.share and (
            self.directory.is_relative_to(other.directory) or other.directory.is_relative_to(self.directory)
        )

    def matches_mount(self, source: str, mount_root: str) -> bool:
        unc = _unescape_mount_field(source).replace("\\", "/")
        if not unc.startswith("//"):
            return False
        server, _, share = unc[2:].partition("/")
        location = self.from_fields(server, share)
        if location is None or (self.server, self.share) != (location.server, location.share):
            return False
        # Depending on the CIFS driver, the requested subdirectory may appear
        # in the UNC, in the filesystem root, or in both fields.
        share_root = PurePosixPath("/")
        filesystem_root = PurePosixPath(_unescape_mount_field(mount_root)) if mount_root else share_root
        if filesystem_root == share_root:
            return self.directory == location.directory
        if location.directory not in (share_root, filesystem_root):
            return False
        return self.directory == filesystem_root


def _unescape_mount_field(value: str) -> str:
    return re.sub(r"\\(040|011|012|134)", lambda match: chr(int(match[1], 8)), value)


@contextmanager
def open_linux_mount_root(directory: Path, mount_id: str) -> Iterator[int]:
    # A mount hidden by an ancestor overmount can still appear in mountinfo.
    # Check the actual path's mount ID and keep operations on that descriptor.
    descriptor = os.open(directory, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require_linux_mount_id(descriptor, mount_id)
        yield descriptor
    finally:
        os.close(descriptor)


def require_linux_mount_id(descriptor: int, mount_id: str) -> None:
    fdinfo = Path(f"/proc/self/fdinfo/{descriptor}").read_text(encoding="ascii")
    if not any(line.split() == ["mnt_id:", mount_id] for line in fdinfo.splitlines()):
        raise OSError("SMB 挂载已被覆盖或变更")


def stat_linux_mount_root(directory: Path, mount_id: str) -> os.stat_result:
    with open_linux_mount_root(directory, mount_id) as descriptor:
        return os.fstat(descriptor)


class SmbShareConflict(ValueError):
    """A configured media root already owns an overlapping SMB directory."""
