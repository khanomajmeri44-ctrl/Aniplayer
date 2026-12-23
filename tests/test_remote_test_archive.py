"""Remote collection needs explicit tool dependencies without shipping runtime data."""
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

from tools import run_remote_backend_tests as remote


def test_archive_collects_setup_dependency_without_runtime(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "source"
    real_root = remote.ROOT
    for name in remote.ARCHIVE_FILES:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((real_root / name).read_bytes())
    for directory in remote.ARCHIVE_DIRS:
        (root / directory).mkdir(exist_ok=True)
        (root / directory / "fixture.py").write_text("# source\n", encoding="utf-8")
        (root / directory / "__pycache__").mkdir()
        (root / directory / "__pycache__" / "private.pyc").write_bytes(b"excluded")
        (root / directory / "state.db").write_bytes(b"excluded")
        (root / directory / "runtime.json").write_text("excluded")
        (root / directory / "link.py").symlink_to(root / directory / "state.db")
    # Do not fix the import by recursively shipping tools and its local artifacts.
    for name in ("tools/local-token.json", "tools/debug.log", "state.db", ".env"):
        (root / name).write_text("excluded", encoding="utf-8")
    monkeypatch.setattr(remote, "ROOT", root)
    archive = tmp_path / "source.tar.gz"
    remote.build_archive(archive)
    unpacked = tmp_path / "unpacked"
    with tarfile.open(archive) as bundle:
        assert set(bundle.getnames()) == set(remote.ARCHIVE_FILES) | {
            "backend/fixture.py", "tests/fixture.py",
        }
        # Extract only members from the asserted source allowlist.
        for member in bundle.getmembers():
            target = unpacked / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            content = bundle.extractfile(member)
            assert content is not None
            target.write_bytes(content.read())
    result = subprocess.run(
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0, sys.argv[1]); "
         "from pathlib import Path; import tools.weaknet_local_env as setup; "
         "assert Path(setup.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve()); "
         "assert callable(setup.wait_for_scan)",
         str(unpacked)],
        cwd=tmp_path, capture_output=True, text=True, timeout=10, check=False,
    )
    assert result.returncode == 0, result.stderr

def test_command_keeps_login_warnings_out_of_success_protocol():
    class Channel:
        def __init__(self, status):
            self.status = status

        def exec_command(self, command, timeout):
            return (
                None,
                SimpleNamespace(read=lambda: b"123\n", channel=SimpleNamespace(recv_exit_status=lambda: self.status)),
                SimpleNamespace(read=lambda: b"login warning\n"),
            )

    assert remote.read_command(Channel(0), "launch") == (0, "123\n")
    assert remote.read_command(Channel(1), "launch") == (1, "123\nlogin warning\n")


def test_status_detects_dead_process_even_if_log_contains_state(tmp_path, monkeypatch):
    args = SimpleNamespace(job_id="a" * 32, tail=10, cleanup=False)
    monkeypatch.setattr(remote, "connect", lambda _: SimpleNamespace(close=lambda: None))
    for status, expected in [("failed", 1), ("running", 0), ("complete\n0", 0), ("complete\n2", 2)]:
        output = f"STATE={status}\nLOG\nSTATE=complete\n0"
        monkeypatch.setattr(remote, "read_command", lambda *args, output=output: (0, output))
        assert remote.status(args) == expected


def test_isolated_archive_keeps_all_legacy_case_ids(tmp_path: Path) -> None:
    """Check the actual entry point recursively, including mixins and re-exported test classes."""
    archive = tmp_path / "job.tar.gz"
    remote.build_archive(archive)
    unpacked = tmp_path / "unpacked"
    with tarfile.open(archive) as bundle:
        # Only Python sources from the reviewed test bundle are needed for discovery.
        for member in bundle.getmembers():
            if member.name.endswith(".py"):
                assert member.isfile()
                target = unpacked / member.name
                assert target.resolve().is_relative_to(unpacked.resolve())
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = bundle.extractfile(member)
                assert stream is not None
                target.write_bytes(stream.read())

    discover = """
import sys
import unittest
from pathlib import Path

root = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(root), str(root / 'backend')]
import test_ab_bangumi_monitor as entry

def collect(suite):
    for case in suite:
        if isinstance(case, unittest.TestSuite):
            yield from collect(case)
        else:
            assert Path(sys.modules[type(case).__module__].__file__).resolve().is_relative_to(root)
            yield case.id()

suite = unittest.defaultTestLoader.loadTestsFromModule(entry)
for case_id in sorted(collect(suite)):
    print(case_id)
"""

    def case_ids(root: Path) -> list[str]:
        result = subprocess.run(
            [sys.executable, "-I", "-c", discover, str(root)], cwd=tmp_path,
            capture_output=True, text=True, timeout=30, check=False,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.splitlines()

    original_ids = case_ids(remote.ROOT)
    assert original_ids and len(original_ids) == len(set(original_ids))
    assert case_ids(unpacked) == original_ids
