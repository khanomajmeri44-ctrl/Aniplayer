"""Prove process cleanup independently of application code and of other jobs."""

import os
import subprocess
import sys

import pytest
from process_test_support import proc_stopped, process_stopped, ps_stopped


def test_live_process_then_reaped_child():
    assert not process_stopped(os.getpid())
    with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE) as child:
        try:
            assert not process_stopped(child.pid)
        finally:
            child.communicate(timeout=5)
    assert child.returncode == 0
    assert process_stopped(child.pid)


@pytest.mark.parametrize(("state", "dead"), [(b"S", False), (b"T", False), (b"D", False), (b"Z", True), (b"X", True)])
def test_proc_uses_state_after_final_parenthesis(tmp_path, state, dead):
    stat = tmp_path / "stat"
    stat.write_bytes(b"123 (odd) Z (\xff\n)) " + state + b" 1 2 3\n")
    assert proc_stopped(123, stat) is dead


@pytest.mark.parametrize("contents", [b"", b"123 (bad", b"124 (other) Z 1", b"123 (cmd) ZZZ 1", b"123 (cmd)"])
def test_corrupt_or_wrong_identity_cannot_prove_stop(tmp_path, contents):
    stat = tmp_path / "stat"
    stat.write_bytes(contents)
    with pytest.raises(ValueError):
        proc_stopped(123, stat)


def test_missing_proc_does_not_prove_a_live_pid_is_gone(tmp_path):
    with pytest.raises(RuntimeError):
        proc_stopped(os.getpid(), tmp_path / "missing")


@pytest.mark.parametrize(("status", "dead"), [(" S+\n", False), ("T", False), (" Z+\n", True)])
def test_ps_status_with_platform_flags(monkeypatch, status, dead):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0, status))
    assert ps_stopped(os.getpid()) is dead


@pytest.mark.parametrize(("rc", "status"), [(1, ""), (2, "Z"), (0, ""), (0, "Z\nS")])
def test_ps_failure_or_ambiguous_output_does_not_pass_live_pid(monkeypatch, rc, status):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], rc, status))
    with pytest.raises((RuntimeError, ValueError)):
        ps_stopped(os.getpid())


def test_permission_error_cannot_be_treated_as_exit(monkeypatch, tmp_path):
    def denied(pid, sig):
        assert sig == 0
        raise PermissionError

    monkeypatch.setattr(os, "kill", denied)
    with pytest.raises(PermissionError):
        proc_stopped(os.getpid(), tmp_path / "missing")


@pytest.mark.parametrize("pid", [0, -1])
def test_group_ids_are_not_individual_processes(pid):
    with pytest.raises(ValueError):
        process_stopped(pid)
