from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time

import pytest
from process_test_support import process_stopped


def test_invalid_cached_identity_never_authorizes_a_signal(tmp_path, monkeypatch):
    from ab_monitor.playback.transcode_restart_control import PidfdTranscodeRestartControl

    calls = []
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda *args: calls.append(args), raising=False)
    control = PidfdTranscodeRestartControl(executable=lambda: sys.executable, directory=lambda: tmp_path)
    assert not control.stop("a" * 64, {"pid": os.getpid()})
    assert calls == [] and control.active_keys() == set()


linux = pytest.mark.skipif(sys.platform != "linux", reason="Actual restart acceptance requires Linux pidfds")


@contextlib.contextmanager
def legacy_launched(tmp_path):
    """Actual pre-upgrade child: no generation stamp, stdout owns cache log."""
    from ab_monitor.playback.transcode_restart_control import PidfdTranscodeRestartControl

    key = "b" * 64
    directory = tmp_path / "cache" / key
    directory.mkdir(parents=True)
    environment = dict(os.environ)
    environment.pop("ANIPLAYER_TRANSCODE_GENERATION", None)
    with (directory / "ffmpeg.log").open("ab", buffering=0) as log:
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import time;time.sleep(30)",
                "-hls_segment_filename",
                str(directory / "seg_%05d.ts"),
                str(directory / "index.m3u8"),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=environment,
        )
        control = PidfdTranscodeRestartControl(executable=lambda: sys.executable, directory=lambda: tmp_path / "cache")
        try:
            yield control, child, key, directory
        finally:
            # Only the actual unreaped Popen from this fixture can authorize cleanup.
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)


@linux
def test_legacy_key_directory_alias_cannot_authorize_another_session(tmp_path):
    with legacy_launched(tmp_path) as (control, child, _key, directory):
        alias = "d" * 64
        (directory.parent / alias).symlink_to(directory.name, target_is_directory=True)
        with pytest.raises(ValueError):
            control._identity(alias, child.pid, "legacy", lambda: None, legacy=True)
        phases = []
        assert not control.stop(alias, {"pid": child.pid}, authorize=lambda: phases.append(True))
        assert phases == [] and child.poll() is None


@linux
def test_legacy_restart_requires_owned_log_and_stops_actual_preupgrade_child(tmp_path):
    with legacy_launched(tmp_path) as (control, child, key, _directory):
        phases = []
        assert control.stop(key, {"pid": child.pid, "state": "running"}, authorize=lambda: phases.append(True))
        assert phases == [True]
        assert child.wait(timeout=5) < 0
        assert control.active_keys() == set() and control.open_handle_count() == 0


@linux
@pytest.mark.parametrize("replacement", ["missing", "different", "symlink", "hardlink"])
def test_legacy_restart_rejects_log_without_exclusive_live_stdout_identity(tmp_path, replacement):
    with legacy_launched(tmp_path) as (control, child, key, directory):
        log = directory / "ffmpeg.log"
        saved = directory / "original.log"
        log.rename(saved)
        if replacement == "different":
            log.write_bytes(b"different inode")
        elif replacement == "symlink":
            log.symlink_to(saved)
        elif replacement == "hardlink":
            os.link(saved, log)
        phases = []
        assert not control.stop(key, {"pid": child.pid}, authorize=lambda: phases.append(True))
        assert child.poll() is None and phases == []
        assert control.open_handle_count() == 0


@linux
@pytest.mark.parametrize("bad_stamp", [None, {}, {"pid": 123}])
def test_malformed_modern_stamp_never_falls_back_to_legacy_log_proof(tmp_path, bad_stamp):
    with legacy_launched(tmp_path) as (control, child, key, _directory):
        assert not control.stop(key, {"pid": child.pid, "_process_identity": bad_stamp})
        assert child.poll() is None


@linux
def test_legacy_log_replacement_during_authorization_delivers_no_signal(tmp_path):
    with legacy_launched(tmp_path) as (control, child, key, directory):
        phases = []

        def authorize():
            (directory / "ffmpeg.log").rename(directory / "old.log")
            (directory / "ffmpeg.log").write_bytes(b"replacement")
            phases.append(True)

        assert not control.stop(key, {"pid": child.pid}, authorize=authorize)
        assert phases == [True] and child.poll() is None
        assert control.open_handle_count() == 0


def launched(tmp_path, code="import time;time.sleep(30)"):
    from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl
    from ab_monitor.playback.transcode_restart_control import PidfdTranscodeRestartControl

    key = "a" * 64
    native = NativeTranscodeProcessControl(executable=lambda: sys.executable, directory=lambda: tmp_path / "cache")
    restart = PidfdTranscodeRestartControl(executable=lambda: sys.executable, directory=lambda: tmp_path / "cache")
    directory = tmp_path / "cache" / key
    handle = native.spawn(
        key,
        [
            sys.executable,
            "-c",
            code,
            "-hls_segment_filename",
            str(directory / "seg_%05d.ts"),
            str(directory / "index.m3u8"),
        ],
    )
    identity = restart.capture(key, handle.pid, handle.generation)
    assert identity is not None
    return native, restart, handle, identity


@linux
def test_modern_process_with_missing_stamp_cannot_use_legacy_log_proof(tmp_path):
    native, restart, handle, _identity = launched(tmp_path)
    try:
        phases = []
        assert not restart.stop(handle.key, {"pid": handle.pid}, authorize=lambda: phases.append(True))
        assert phases == [] and native.poll(handle) is None
    finally:
        native.stop(handle)


@linux
@pytest.mark.parametrize("field", ["start_ticks", "boot_id", "command_sha256", "executable_sha256", "generation"])
def test_changed_restart_identity_cannot_signal_owned_process(tmp_path, field):
    native, restart, handle, identity = launched(tmp_path)
    try:
        value = identity.to_payload()
        if field == "start_ticks":
            value[field] += 1
        elif field == "generation":
            value[field] = "malformed"
        else:
            value[field] = "0" * len(value[field])
        assert not restart.stop(handle.key, {"pid": handle.pid, "_process_identity": value})
        assert native.poll(handle) is None
        assert restart.active_keys() == set()
    finally:
        native.stop(handle)


@linux
def test_new_restart_control_stops_original_process_group_and_closes_its_pidfd(tmp_path):
    from ab_monitor.playback.transcode_restart_control import PidfdTranscodeRestartControl

    native, _, handle, identity = launched(tmp_path)
    restarted = PidfdTranscodeRestartControl(executable=lambda: sys.executable, directory=lambda: tmp_path / "cache")
    phases = []
    try:
        assert restarted.stop(
            handle.key,
            {"pid": handle.pid, "_process_identity": identity.to_payload()},
            authorize=lambda: phases.append(True),
        )
        assert len(phases) == 1
        assert native.wait(handle, timeout=5) < 0 and native.log_closed(handle)
        assert restarted.active_keys() == set()
        assert restarted.open_handle_count() == 0
    finally:
        native.stop(handle)


@linux
def test_group_kill_uses_pinned_group_after_leader_exits_and_child_ignores_term(tmp_path):
    child_file = tmp_path / "child-pid"
    child_code = (
        "import os,signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);path="
        + repr(str(child_file))
        + ";open(path+'.tmp','w').write(str(os.getpid()));os.replace(path+'.tmp',path);time.sleep(30)"
    )
    parent_code = (
        "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(child_code) + "]);time.sleep(30)"
    )
    native, restart, handle, identity = launched(tmp_path, parent_code)
    child_descriptor = None
    try:
        deadline = time.monotonic() + 5
        while not child_file.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        child = int(child_file.read_text())
        child_descriptor = os.pidfd_open(child)
        assert restart.stop(handle.key, {"pid": handle.pid, "_process_identity": identity.to_payload()})
        assert native.wait(handle, timeout=5) < 0
        assert process_stopped(child)
        assert restart.open_handle_count() == 0
    finally:
        if child_descriptor is not None:
            with contextlib.suppress(ProcessLookupError):
                signal.pidfd_send_signal(child_descriptor, signal.SIGKILL)
            os.close(child_descriptor)
        native.stop(handle)


@linux
def test_exit_during_authorization_never_signals_a_replacement_process(tmp_path):
    native, restart, handle, identity = launched(tmp_path)
    phases = []

    def authorize():
        native.stop(handle)
        phases.append(True)

    try:
        assert not restart.stop(
            handle.key, {"pid": handle.pid, "_process_identity": identity.to_payload()}, authorize=authorize
        )
        assert phases == [True]
        assert restart.open_handle_count() == 0
    finally:
        native.stop(handle)


@linux
def test_loss_after_term_retains_group_handle_without_unchecked_cleanup_io(tmp_path, monkeypatch):
    from ab_monitor.jobs.execution import ExecutionCanceled

    native, restart, handle, identity = launched(
        tmp_path, "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(30)"
    )
    original_live = restart._live
    observations = []

    def interrupted_live(group, check):
        observations.append(True)
        if len(observations) > 1:
            raise OSError("cleanup must not perform unchecked process IO")
        raise ExecutionCanceled("controlled loss after TERM")

    monkeypatch.setattr(restart, "_live", interrupted_live)
    try:
        with pytest.raises(ExecutionCanceled, match="after TERM"):
            restart.stop(handle.key, {"pid": handle.pid, "_process_identity": identity.to_payload()})
        assert len(observations) == 1
        assert restart.open_handle_count() == 1
    finally:
        monkeypatch.setattr(restart, "_live", original_live)
        native.stop(handle)
        assert restart.active_keys() == set()
        assert restart.open_handle_count() == 0


@linux
@pytest.mark.parametrize("stop_signal", ["cancel", "reclaim"])
@pytest.mark.parametrize("outcome", ["value", "error"])
def test_sqlite_loss_during_restart_authorization_delivers_no_signal_and_releases_pidfd(tmp_path, stop_signal, outcome):
    import threading

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.repositories.state import StateRepository

    native, restart, handle, identity = launched(tmp_path)
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    actor = JobActor(user_id="owner")
    job = jobs.submit(JobSubmission(job_type="agent_search", title="restart process stop", actor=actor)).job["id"]
    claim = jobs.claim(job)
    context = jobs.execution_context(job, claim.token)
    entered, release = threading.Event(), threading.Event()
    errors, phases, values, commits = [], [], [], []

    def authorize():
        entered.set()
        assert release.wait(5)
        if outcome == "error":
            raise OSError("controlled late restart authorization")
        context.checkpoint()
        assert jobs.enter_uncancelable_phase(job, token=claim.token, reason="restart stop").ok
        phases.append(True)

    def execute():
        try:
            with external_execution(context.checkpoint, lambda callback: commits.append(True)):
                values.append(
                    restart.stop(
                        handle.key, {"pid": handle.pid, "_process_identity": identity.to_payload()}, authorize=authorize
                    )
                )
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(3)
        started = time.monotonic()
        for _ in range(100):
            assert jobs.get(job)["status"] == "running"
        assert time.monotonic() - started < 5
        if stop_signal == "cancel":
            jobs.job_action({"job_id": job, "action": "cancel"}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(job).ok
    finally:
        release.set()
        worker.join(5)
        deadline = time.monotonic() + 3
        while restart.guard._inflight and time.monotonic() < deadline:
            time.sleep(0.01)
        repository.engine.dispose()
    try:
        assert not worker.is_alive() and not restart.guard._inflight
        assert len(errors) == 1 and isinstance(
            errors[0], ExecutionCanceled if stop_signal == "cancel" else ExecutionLost
        )
        assert phases == values == commits == []
        assert native.poll(handle) is None
        assert restart.open_handle_count() == 0 and restart.active_keys() == set()
    finally:
        native.stop(handle)
