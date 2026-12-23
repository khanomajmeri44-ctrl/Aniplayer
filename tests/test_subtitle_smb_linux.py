"""Exercise verified subtitle directories with Linux descriptors and real file operations."""

import sys
from dataclasses import replace
from pathlib import Path

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.playback.files import GuardedMediaFiles
from ab_monitor.playback.subtitle_mutations import GeneratedSubtitlePublication, GuardedSubtitleWrites
from ab_monitor.playback.subtitle_source import SubtitleVideoBinding
from ab_monitor.rules.smb_locations import read_linux_mount_table
from ab_monitor.uploads import mount_writes
from ab_monitor.uploads.mount_writes import UploadDirectories, UploadStorageUnavailable


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Requires Linux mount and fdinfo")
def test_subtitle_mutations_use_verified_descriptor_and_recheck_after_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path.resolve()
    directory = root / "Show"
    directory.mkdir()
    source = directory / "01.mkv"
    source.write_bytes(b"existing video")
    table = read_linux_mount_table()
    assert table
    covering = max((key for key in table if root.is_relative_to(key)), key=lambda key: len(Path(key).parts))
    # Stub CIFS metadata only. Directory opens, fdinfo and publications are real.
    mount = replace(table[covering], filesystem="cifs", source="//fixture.test/Expected", mount_root="/")
    mounts = {str(root): mount}
    monkeypatch.setattr(mount_writes, "read_linux_mount_table", lambda: mounts)
    directories = UploadDirectories(lambda: [{
        "host_path": str(root), "mount_type": "smb", "smb_server": "fixture.test",
        "smb_share": "Expected", "enabled": True,
    }], None, root.parent)
    writes, execution = GuardedSubtitleWrites(directory=directories.directory), ContextExternalExecution()
    binding = SubtitleVideoBinding.capture(source, GuardedMediaFiles())
    target = directory / "01.srt"

    def revoke_mount() -> None:
        mounts.clear()

    assert writes.writable(directory, execution=execution)
    with directories.directory(directory, False, 0) as pinned:
        assert pinned.parent == Path("/proc/self/fd") and pinned.samefile(directory)
    stage = writes.stage(directory, b"initial", ".srt", execution=execution)
    with pytest.raises(UploadStorageUnavailable, match="SMB"):
        writes.publish_new(stage, target, execution=execution, authorize=revoke_mount, binding=binding)
    assert not target.exists()
    mounts[str(root)] = mount
    assert writes.publish_new(stage, target, execution=execution, authorize=lambda: None, binding=binding) == target
    writes.discard(stage)
    assert target.read_bytes() == b"initial"

    stage = writes.stage(directory, b"replacement", ".srt", execution=execution)
    version = writes.identity(target, execution=execution)
    with pytest.raises(UploadStorageUnavailable, match="SMB"):
        writes.publish_new(stage, target, execution=execution, authorize=revoke_mount, binding=binding,
                           generated=GeneratedSubtitlePublication(version))
    assert target.read_bytes() == b"initial"
    mounts[str(root)] = mount
    writes.publish_new(stage, target, execution=execution, authorize=lambda: None, binding=binding,
                       generated=GeneratedSubtitlePublication(version))
    writes.discard(stage)
    assert target.read_bytes() == b"replacement"

    version = writes.identity(target, execution=execution)
    with pytest.raises(UploadStorageUnavailable, match="SMB"):
        writes.remove_local(target, directory, version, execution=execution, authorize=revoke_mount)
    assert target.read_bytes() == b"replacement"
    mounts[str(root)] = mount
    writes.remove_local(target, directory, version, execution=execution, authorize=lambda: None)
    assert not target.exists() and not list(directory.glob("*.stage"))
    assert source.read_bytes() == b"existing video"
