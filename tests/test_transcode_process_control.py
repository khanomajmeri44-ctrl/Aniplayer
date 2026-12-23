from __future__ import annotations

import errno
import os
import shutil
import sys

import pytest
from process_test_support import process_stopped


def configured(tmp_path, executable=sys.executable):
    from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl

    return NativeTranscodeProcessControl(executable=lambda: executable, directory=lambda: tmp_path / "cache")


def sleep_command(control, key="a" * 64):
    directory = control.directory() / key
    return [
        sys.executable,
        "-c",
        "import time;time.sleep(30)",
        "-hls_segment_filename",
        str(directory / "seg_%05d.ts"),
        str(directory / "index.m3u8"),
    ]


def test_owned_native_process_start_stop_closes_log_and_source_is_untouched(tmp_path):
    control = configured(tmp_path)
    source = tmp_path / "source.mkv"
    source.write_bytes(b"preserved media")
    handle = control.spawn("a" * 64, sleep_command(control))
    try:
        assert handle.pid > 0 and control.poll(handle) is None
        assert control.stop(handle) and control.poll(handle) is not None
        assert not control.stop(handle)
        assert control.log_closed(handle)
        assert source.read_bytes() == b"preserved media"
    finally:
        control.stop(handle)


@pytest.mark.skipif(not hasattr(os, "getpriority"), reason="Native process priority requires POSIX")
def test_owned_transcode_child_retains_original_priority_ten(tmp_path):
    control = configured(tmp_path)
    handle = control.spawn("a" * 64, sleep_command(control))
    try:
        assert os.getpriority(os.PRIO_PROCESS, handle.pid) == 10
    finally:
        control.stop(handle)


def test_live_child_poll_does_not_allocate_storage_producers(tmp_path, monkeypatch):
    control = configured(tmp_path)
    handle = control.spawn("a" * 64, sleep_command(control))
    native = control.guard._run
    producers = []

    def observed(*args, **kwargs):
        producers.append(args[1])
        return native(*args, **kwargs)

    try:
        monkeypatch.setattr(control.guard, "_run", observed)
        for _ in range(100):
            assert control.poll(handle) is None
        assert producers == []
    finally:
        monkeypatch.setattr(control.guard, "_run", native)
        control.stop(handle)


def test_live_child_query_returns_conservatively_while_stop_owns_mutex(tmp_path):
    import threading
    import time

    control = configured(tmp_path)
    handle = control.spawn("a" * 64, sleep_command(control))
    entry = control._entry(handle)
    entered, release = threading.Event(), threading.Event()

    def owned_stop_phase():
        with entry.mutex:
            entered.set()
            release.wait(2)

    worker = threading.Thread(target=owned_stop_phase)
    worker.start()
    try:
        assert entered.wait(2)
        before = time.monotonic()
        assert control.poll(handle) is None
        assert time.monotonic() - before < 0.2
    finally:
        release.set()
        worker.join(3)
        control.stop(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="Original group authority requires Linux pidfds")
@pytest.mark.parametrize("leader_exit", ["term", "natural"])
def test_owned_group_stays_tracked_until_term_ignoring_descendant_is_gone(tmp_path, leader_exit):
    import contextlib
    import signal
    import time

    key = "a" * 64
    control = configured(tmp_path)
    pid_path, release = tmp_path / "child-pid", tmp_path / "leader-release"
    child_code = (
        "import os,signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);path="
        + repr(str(pid_path))
        + ";open(path+'.tmp','w').write(str(os.getpid()));os.replace(path+'.tmp',path);time.sleep(30)"
    )
    parent_code = (
        "import pathlib,subprocess,sys,time;subprocess.Popen([sys.executable,'-c',"
        + repr(child_code)
        + "]);release=pathlib.Path("
        + repr(str(release))
        + ");deadline=time.monotonic()+30\nwhile not release.exists() and time.monotonic()<deadline:time.sleep(.01)"
    )
    command = sleep_command(control)
    command[2] = parent_code
    handle = control.spawn(key, command)
    group = control._entry(handle).group
    assert group is not None, "Group acceptance requires the stable original kernel handle"
    child_descriptor = None
    try:
        deadline = time.monotonic() + 5
        while not pid_path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        child = int(pid_path.read_text())
        child_descriptor = os.pidfd_open(child)
        if leader_exit == "natural":
            release.touch()
            deadline = time.monotonic() + 5
            # Observe the actual parent exit without depending on Native.poll,
            # which correctly remains active while a descendant still lives.
            while control._entry(handle).process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert control._entry(handle).process.returncode == 0
            assert control.poll(handle) is None
            assert control.active_handles() == (handle,)
            with pytest.raises(ValueError, match="already active"):
                control.spawn(key, sleep_command(control))
        assert control.stop(handle)
        assert process_stopped(child)
        assert control.poll(handle) is not None and control.log_closed(handle)
        assert group.closed
        assert control.active_handles() == ()
    finally:
        release.touch()
        if child_descriptor is not None:
            with contextlib.suppress(ProcessLookupError):
                signal.pidfd_send_signal(child_descriptor, signal.SIGKILL)
            os.close(child_descriptor)
        control.stop(handle)


@pytest.mark.skipif(sys.platform != "linux", reason="Actual descendant cleanup requires Linux group handles")
def test_cancelled_owned_launch_cleans_late_term_ignoring_group_without_task_context(tmp_path, monkeypatch):
    import contextlib
    import signal
    import subprocess
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl

    pid_path = tmp_path / "child-pid"
    child_code = (
        "import os,signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);path="
        + repr(str(pid_path))
        + ";open(path+'.tmp','w').write(str(os.getpid()));os.replace(path+'.tmp',path);time.sleep(30)"
    )
    parent_code = (
        "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(child_code) + "]);time.sleep(30)"
    )
    control = NativeTranscodeProcessControl(
        executable=lambda: sys.executable,
        directory=lambda: tmp_path / "cache",
        guard=MediaStorageGuard(root_cooldown=0.1),
    )
    command = sleep_command(control)
    command[2] = parent_code
    original = subprocess.Popen
    entered, release, canceled = threading.Event(), threading.Event(), threading.Event()
    children, errors = [], []

    def delayed(*args, **kwargs):
        process = original(*args, **kwargs)
        children.append(process)
        deadline = time.monotonic() + 5
        while not pid_path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        entered.set()
        assert release.wait(5)
        return process

    def check():
        if canceled.is_set():
            raise ExecutionCanceled("controlled unreturned process cancellation")

    def caller():
        try:
            with external_execution(check):
                control.spawn("a" * 64, command, authorize=lambda: None)
        except BaseException as error:
            errors.append(error)

    monkeypatch.setattr(subprocess, "Popen", delayed)
    worker = threading.Thread(target=caller)
    worker.start()
    child_fd = None
    try:
        assert entered.wait(5)
        child_fd = os.pidfd_open(int(pid_path.read_text()))
        canceled.set()
        worker.join(1)
        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled)
        # The caller has left before the producer can publish any handle; only
        # producer rollback can own this actual late child's group cleanup.
        release.set()
        deadline = time.monotonic() + 5
        while control.guard._inflight and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not control.guard._inflight
        assert children[0].poll() is not None
        import select

        poller = select.poll()
        poller.register(child_fd, select.POLLIN)
        assert poller.poll(0), "unreturned grandchild must not outlive canceled launch"
        assert control.active_handles() == ()
    finally:
        release.set()
        worker.join(2)
        if child_fd is not None:
            with contextlib.suppress(ProcessLookupError):
                signal.pidfd_send_signal(child_fd, signal.SIGKILL)
            os.close(child_fd)
        for process in children:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)
        for handle in control.active_handles():
            control.stop(handle, authorize=lambda: None)


def test_unregistered_cached_pid_and_forged_handle_cannot_signal_this_process(tmp_path):
    from ab_monitor.playback.transcode_process_control import TranscodeProcessHandle

    control = configured(tmp_path)
    forged = TranscodeProcessHandle("a" * 64, "forged", os.getpid())
    assert control.stop(forged) is False
    assert control.active_handles() == ()


def test_before_spawn_cancellation_never_creates_process_or_log(tmp_path):
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled

    control = configured(tmp_path)
    checkpoints = []

    def check():
        checkpoints.append(True)
        # external_execution itself checks on entry; fail inside spawn.
        if len(checkpoints) > 1:
            raise ExecutionCanceled("controlled before spawn")

    with pytest.raises(ExecutionCanceled), external_execution(check):
        control.spawn("a" * 64, sleep_command(control))
    assert control.active_handles() == () and not (tmp_path / "cache").exists()
    assert len(checkpoints) == 2


def test_scoped_spawn_needs_phase_and_never_holds_job_commit_during_native_io(tmp_path):
    from ab_monitor.capabilities.external import external_execution

    control = configured(tmp_path)
    commits = []
    with (
        external_execution(lambda: None, lambda callback: commits.append(callback)),
        pytest.raises(RuntimeError, match="phase"),
    ):
        control.spawn("a" * 64, sleep_command(control))
    assert not commits and control.active_handles() == ()


def test_actual_ffmpeg_outputs_complete_hls_and_owned_log_is_closed(tmp_path):
    executable = shutil.which("ffmpeg")
    assert executable, "Native FFmpeg acceptance requires the configured tool"
    control = configured(tmp_path, executable)
    key = "b" * 64
    directory = tmp_path / "cache" / key
    command = [
        executable,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=160x90:rate=24",
        "-t",
        "3",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-threads",
        "1",
        "-g",
        "24",
        "-f",
        "hls",
        "-hls_time",
        "1",
        "-hls_list_size",
        "0",
        "-hls_playlist_type",
        "event",
        "-hls_flags",
        "independent_segments+temp_file",
        "-hls_segment_filename",
        str(directory / "seg_%05d.ts"),
        str(directory / "index.m3u8"),
    ]
    handle = control.spawn(key, command)
    try:
        assert control.wait(handle, timeout=10) == 0
        assert "#EXT-X-ENDLIST" in (directory / "index.m3u8").read_text()
        assert len(list(directory.glob("seg_*.ts"))) == 3
        assert control.log_closed(handle)
        assert control.active_handles() == ()
    finally:
        control.stop(handle)


@pytest.mark.parametrize("field", ("executable", "output", "segment"))
def test_spawn_rejects_command_or_output_outside_configured_owner(tmp_path, field):
    control = configured(tmp_path)
    command = sleep_command(control)
    if field == "executable":
        command[0] = "/not-the-configured-executable"
    elif field == "output":
        command[-1] = str(tmp_path / "foreign.m3u8")
    else:
        command[-2] = str(tmp_path / "foreign_%05d.ts")
    with pytest.raises(ValueError):
        control.spawn("a" * 64, command)
    assert control.active_handles() == () and not (tmp_path / "foreign.m3u8").exists()


def test_blocked_native_launch_has_bounded_wait_and_late_child_is_reaped(tmp_path, monkeypatch):
    import subprocess
    import threading
    import time

    from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang
    from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl

    entered, release = threading.Event(), threading.Event()
    children = []
    native = subprocess.Popen

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        child = native(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", delayed)
    control = NativeTranscodeProcessControl(
        executable=lambda: sys.executable,
        directory=lambda: tmp_path / "cache",
        timeout=0.08,
        guard=MediaStorageGuard(root_cooldown=0.1),
    )
    before = time.monotonic()
    try:
        with pytest.raises(MediaStorageHang):
            control.spawn("a" * 64, sleep_command(control))
        assert entered.is_set() and time.monotonic() - before < 0.8
        # Other process queries must not block behind native Popen I/O.
        assert control.active_handles() == ()
    finally:
        release.set()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and (not children or children[0].poll() is None or control.active_handles()):
        time.sleep(0.01)
    assert len(children) == 1 and children[0].poll() is not None
    assert control.active_handles() == ()


def test_wait_observes_cancellation_without_reaping_or_stopping_unowned_pid(tmp_path):
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled

    control = configured(tmp_path)
    handle = control.spawn("a" * 64, sleep_command(control))
    cancelled = threading.Event()
    timer = threading.Timer(0.08, cancelled.set)

    def check():
        if cancelled.is_set():
            raise ExecutionCanceled("controlled while waiting")

    timer.start()
    before = time.monotonic()
    try:
        with pytest.raises(ExecutionCanceled), external_execution(check):
            control.wait(handle, timeout=2)
        assert time.monotonic() - before < 0.7
        assert control.poll(handle) is None
    finally:
        timer.cancel()
        control.stop(handle)


def test_failed_generation_nonce_never_launches_child(tmp_path, monkeypatch):
    import secrets
    import subprocess

    control = configured(tmp_path)
    launched = []

    def fail_nonce(*args):
        raise RuntimeError("controlled nonce failure")

    def forbid(*args, **kwargs):
        launched.append(True)
        raise AssertionError("must allocate nonce before Popen")

    monkeypatch.setattr(secrets, "token_hex", fail_nonce)
    monkeypatch.setattr(subprocess, "Popen", forbid)
    with pytest.raises(RuntimeError, match="nonce failure"):
        control.spawn("a" * 64, sleep_command(control))
    assert launched == [] and control.active_handles() == ()


@pytest.mark.parametrize("stage", ("log", "authorize"))
@pytest.mark.parametrize("signal", ("cancel", "reclaim"))
@pytest.mark.parametrize("outcome", ("value", "error"))
def test_real_sqlite_execution_rejects_late_launch_without_holding_task_queries(
    tmp_path, monkeypatch, stage, signal, outcome
):
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    actor = JobActor(user_id="owner")
    job = jobs.submit(JobSubmission(job_type="agent_search", title="process launch", actor=actor)).job["id"]
    claim = jobs.claim(job)
    context = jobs.execution_context(job, claim.token)
    entered, release = threading.Event(), threading.Event()
    phases, errors, values, commits = [], [], [], []
    guard = MediaStorageGuard()
    control = NativeTranscodeProcessControl(
        executable=lambda: sys.executable, directory=lambda: tmp_path / "cache", guard=guard
    )
    original_open = os.open

    def block():
        entered.set()
        assert release.wait(5)
        if outcome == "error":
            raise OSError("controlled late " + stage)

    def opened(path, *args, **kwargs):
        if stage == "log" and str(path).split("/")[-1] == "ffmpeg.log":
            block()
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", opened)

    def authorize():
        if stage == "authorize":
            block()
        context.checkpoint()
        assert jobs.enter_uncancelable_phase(job, token=claim.token, reason="native transcode launch").ok
        phases.append(True)

    def execute():
        try:
            with external_execution(context.checkpoint, lambda callback: commits.append(True)):
                values.append(control.spawn("a" * 64, sleep_command(control), authorize=authorize))
        except BaseException as error:
            errors.append(error)

    source = tmp_path / "source.mkv"
    source.write_bytes(b"preserved source")
    thread = threading.Thread(target=execute)
    thread.start()
    try:
        assert entered.wait(3)
        started = time.monotonic()
        for _ in range(100):
            assert jobs.get(job)["status"] == "running"
        assert time.monotonic() - started < 5
        if signal == "cancel":
            jobs.job_action({"job_id": job, "action": "cancel"}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(job).ok
    finally:
        release.set()
        thread.join(5)
        deadline = time.monotonic() + 3
        while guard._inflight and time.monotonic() < deadline:
            time.sleep(0.01)
        repository.engine.dispose()
    assert not thread.is_alive() and not guard._inflight
    assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if signal == "cancel" else ExecutionLost)
    assert phases == values == commits == [] and control.active_handles() == ()
    assert source.read_bytes() == b"preserved source"


def test_native_port_independent_subprocess_imports_current_source_without_old_core(tmp_path):
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    code = """import sys
from pathlib import Path
from ab_monitor.playback import transcode_process_control as domain
assert Path(domain.__file__).resolve().is_relative_to(Path(sys.argv[1])/'backend')
control=domain.NativeTranscodeProcessControl(executable=lambda:sys.executable,directory=lambda:Path(sys.argv[2]))
key='a'*64;directory=Path(sys.argv[2])/key
handle=control.spawn(key,[sys.executable,'-c','print(123)','-hls_segment_filename',str(directory/'seg_%05d.ts'),str(directory/'index.m3u8')])
assert control.wait(handle,timeout=5)==0
assert control.log_closed(handle)
assert not {'ab_bangumi_monitor','ab_monitor_legacy_core'} & set(sys.modules)
print('independent actual child complete')"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(root), str(tmp_path / "cache")],
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0 and "independent actual child complete" in result.stdout, result.stderr


def test_cancel_at_handle_handoff_reaps_child_instead_of_leaking_unreturned_owner(tmp_path):
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl

    cancelled = threading.Event()

    class HandoffGuard(MediaStorageGuard):
        def _run(self, *args, **kwargs):
            result = super()._run(*args, **kwargs)
            if args[1][0] == "spawn":
                cancelled.set()
            return result

    control = NativeTranscodeProcessControl(
        executable=lambda: sys.executable, directory=lambda: tmp_path / "cache", guard=HandoffGuard()
    )

    def check():
        if cancelled.is_set():
            raise ExecutionCanceled("controlled at handoff")

    try:
        with pytest.raises(ExecutionCanceled), external_execution(check):
            control.spawn("a" * 64, sleep_command(control), authorize=lambda: None)
        deadline = time.monotonic() + 2
        while control.active_handles() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert control.active_handles() == ()
    finally:
        for handle in control.active_handles():
            control.stop(handle)


def test_native_process_group_stop_reaps_owned_parent_and_terminates_its_child(tmp_path):
    import time

    control = configured(tmp_path)
    command = sleep_command(control)
    command[2] = (
        "import subprocess,sys,time;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);print(p.pid,flush=True);time.sleep(30)"
    )
    handle = control.spawn("a" * 64, command)
    log = tmp_path / "cache" / ("a" * 64) / "ffmpeg.log"
    child_pid = None
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            text = log.read_text().strip()
            if text:
                child_pid = int(text)
                break
            time.sleep(0.01)
        assert child_pid
        assert control.stop(handle) and control.poll(handle) is not None
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not process_stopped(child_pid):
            time.sleep(0.01)
        assert process_stopped(child_pid)
        assert control.log_closed(handle)
    finally:
        control.stop(handle)


def test_previous_generation_wait_or_stop_never_controls_new_same_key_child(tmp_path):
    control = configured(tmp_path)
    command = sleep_command(control)
    command[2] = "raise SystemExit(7)"
    previous = control.spawn("a" * 64, command)
    assert control.wait(previous, timeout=3) == 7
    current = control.spawn("a" * 64, sleep_command(control))
    try:
        assert control.wait(previous, timeout=0) == 7
        assert not control.stop(previous)
        assert control.poll(current) is None
    finally:
        control.stop(current)


def test_log_symlink_cannot_truncate_outside_cache(tmp_path):
    control = configured(tmp_path)
    directory = tmp_path / "cache" / ("a" * 64)
    directory.mkdir(parents=True)
    foreign = tmp_path / "media.mkv"
    foreign.write_bytes(b"original media")
    (directory / "ffmpeg.log").symlink_to(foreign)
    with pytest.raises(OSError):
        control.spawn("a" * 64, sleep_command(control))
    assert foreign.read_bytes() == b"original media" and control.active_handles() == ()


def test_native_fifo_log_returns_promptly_without_launching_process(tmp_path):
    import time

    control = configured(tmp_path)
    directory = tmp_path / "cache" / ("a" * 64)
    directory.mkdir(parents=True)
    os.mkfifo(directory / "ffmpeg.log")
    start = time.monotonic()
    with pytest.raises((OSError, ValueError)):
        control.spawn("a" * 64, sleep_command(control))
    assert time.monotonic() - start < 0.5 and control.active_handles() == ()


@pytest.mark.skipif(sys.platform not in {"linux", "darwin"}, reason="Native descriptor paths are platform-specific")
def test_second_input_open_rejects_a_new_file_and_releases_both_descriptors(tmp_path, monkeypatch):
    from ab_monitor.playback.files import media_file_version
    from ab_monitor.playback.transcode_input import TranscodeInputChanged
    from ab_monitor.playback.transcode_input_fds import TranscodeInputBinding, bind_transcode_input

    source = tmp_path / "original.mkv"
    replacement = tmp_path / "new.mkv"
    source.write_bytes(b"source")
    replacement.write_bytes(b"new file")
    binding = TranscodeInputBinding(source, media_file_version(source.stat()), embedded_text_subtitles=True)
    command = ["ffmpeg", "-i", str(source), "-filter_complex", f"[0:v]subtitles='{source}':si=0[v]", "out.m3u8"]
    native_open = os.open
    opened = []

    def swap_for_subtitle(path, *args, **kwargs):
        if path != source:
            return native_open(path, *args, **kwargs)
        if opened:
            replacement.replace(source)
        fd = native_open(path, *args, **kwargs)
        opened.append(fd)
        return fd

    monkeypatch.setattr(os, "open", swap_for_subtitle)
    with pytest.raises(TranscodeInputChanged), bind_transcode_input(command, binding, checkpoint=lambda: None):
        pytest.fail("different versions must never enter one process")
    assert len(opened) == 2 and len(set(opened)) == 2
    for fd in opened:
        with pytest.raises(OSError) as error:
            os.fstat(fd)
        assert error.value.errno == errno.EBADF


@pytest.mark.skipif(sys.platform not in {"linux", "darwin"}, reason="Native descriptor paths are platform-specific")
def test_timed_out_input_open_does_not_trip_cache_root_or_leave_a_descriptor(tmp_path, monkeypatch):
    import threading

    from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang
    from ab_monitor.playback.files import media_file_version
    from ab_monitor.playback.transcode_input_fds import TranscodeInputBinding
    from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl

    source = tmp_path / "media" / "original.mkv"
    source.parent.mkdir()
    source.write_bytes(b"source")
    cache = tmp_path / "cache"
    cache.mkdir()
    tracked = cache / "unrelated"
    tracked.write_bytes(b"still available")
    guard = MediaStorageGuard()
    control = NativeTranscodeProcessControl(
        executable=lambda: sys.executable, directory=lambda: cache, timeout=0.3, guard=guard,
    )
    entered, release = threading.Event(), threading.Event()
    binding = TranscodeInputBinding(source, media_file_version(source.stat()), embedded_text_subtitles=True)
    pending = []
    native_open, native_close = os.open, os.close
    cleaned = threading.Event()

    def slow_open(path, *args, **kwargs):
        if path == source:
            entered.set()
            assert release.wait(3)
            fd = native_open(path, *args, **kwargs)
            pending.append(fd)
            return fd
        return native_open(path, *args, **kwargs)

    def observe_close(fd):
        native_close(fd)
        if pending == [fd]:
            cleaned.set()

    monkeypatch.setattr(os, "open", slow_open)
    monkeypatch.setattr(os, "close", observe_close)
    command = sleep_command(control)
    command[-3:-3] = ["-i", str(source), "-filter_complex", f"[0:v]subtitles='{source}':si=0[v]"]
    try:
        with pytest.raises(MediaStorageHang):
            control.spawn("a" * 64, command, source_binding=binding)
        assert entered.is_set()
        assert guard.stat_path(tracked).st_size > 0
    finally:
        release.set()
        assert cleaned.wait(3)
    assert len(pending) == 1
    assert control.active_handles() == ()


def test_phase_directory_swap_is_rejected_before_ffmpeg_launch(tmp_path, monkeypatch):
    import subprocess

    control = configured(tmp_path)
    directory = tmp_path / "cache" / ("a" * 64)
    outside = tmp_path / "foreign"
    outside.mkdir()
    preserved = outside / "media.mkv"
    preserved.write_bytes(b"preserved foreign media")
    launches = []

    def authorize():
        directory.rename(tmp_path / "original-session")
        directory.symlink_to(outside, target_is_directory=True)

    def forbid(*args, **kwargs):
        launches.append(True)
        raise AssertionError("cannot launch after phase directory swap")

    monkeypatch.setattr(subprocess, "Popen", forbid)
    with pytest.raises(ValueError):
        control.spawn("a" * 64, sleep_command(control), authorize=authorize)
    assert launches == [] and preserved.read_bytes() == b"preserved foreign media"
    assert not (outside / "ffmpeg.log").exists() and control.active_handles() == ()


def test_hardlinked_log_cannot_truncate_other_media_inode(tmp_path):
    control = configured(tmp_path)
    directory = tmp_path / "cache" / ("a" * 64)
    directory.mkdir(parents=True)
    source = tmp_path / "media.mkv"
    source.write_bytes(b"preserved hardlink source")
    os.link(source, directory / "ffmpeg.log")
    with pytest.raises(ValueError):
        control.spawn("a" * 64, sleep_command(control))
    assert source.read_bytes() == b"preserved hardlink source" and control.active_handles() == ()
