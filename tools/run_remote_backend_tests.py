"""Submit and inspect isolated backend test jobs on the development server.

Submission returns immediately. Codex Desktop never owns a long-running
pytest process or SSH stream, and the source snapshot excludes runtime state.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import tarfile
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REMOTE_JOB_ROOT = "/tmp/aniplayer-test-jobs"
JOB_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
ARCHIVE_DIRS = ("backend", "tests")
ARCHIVE_FILES = (
    "ab_bangumi_monitor.py",
    "test_ab_bangumi_monitor.py",
    "legacy_test_runtime.py",
    "legacy_playback_cases.py",
    "legacy_video_quota_cases.py",
    "pyproject.toml",
    "Dockerfile",
    "deploy/docker/Dockerfile",
    "docs/contracts/i18n-protocol.json",
    "static/fonts/思源黑体 CN Regular.otf",
    "static/fonts/思源黑体 CN Medium.otf",
    "tools/android-verify.sh",
    "tools/android_player_e2e_env.py",
    "tools/android_startup_acceptance.py",
    "tools/android_subtitle_probe_server.py",
    "tools/check_quality_ffmpeg.py",
    "tools/song_detector/extract_nas_dataset.py",
    "tools/song_detector/prepare_positives.py",
    "tools/check_job_domain_boundaries.py",
    "tools/check_legacy_boundaries.py",
    "tools/worker_scheduling_boundary_rules.py",
    "tools/legacy_facade_checks.py",
    "tools/playback_boundary_rules.py",
    "tools/transcode_boundary_rules.py",
    "tools/catalog_matching_parity_capture.py",
    "tools/catalog_projection_parity_capture.py",
    "tools/catalog_mapping_parity_capture.py",
    "tools/catalog_build_parity_capture.py",
    "tools/catalog_scanning_parity_capture.py",
    "tools/catalog_scanning_boundary_rules.py",
    "tools/media_catalog_projection_boundary_rules.py",
    "tools/replacement_history_parity_capture.py",
    "tools/smart_follow_parity_capture.py",
    "tools/subscription_selection_parity_capture.py",
    "tools/subscription_browse_parity_capture.py",
    "tools/download_execution_parity_capture.py",
    "tools/upload_installation_parity_capture.py",
    "tools/upload_finalization_parity_capture.py",
    "tools/upload_planning_parity_capture.py",
    "tools/upload_execution_parity_capture.py",
    "tools/playback_sources_probe_parity_capture.py",
    "tools/font_catalog_parity_capture.py",
    "tools/playback_thumbnails_parity_capture.py",
    "tools/embedded_media_parity_capture.py",
    "tools/subtitle_rules_parity_capture.py",
    "tools/run_pytest_shards.py",
    "tools/run_remote_backend_tests.py",
    "tools/weaknet_local_env.py",
    "tools/diagnose_ai_safe.py",
    "tools/eval_agent_e2e.py",
    "tools/eval_agent_persona.py",
    "tools/inspect_optimizer_status.py",
    "tools/inspect_seeded_candidates.py",
)
IGNORED_PARTS = {
    "__pycache__",
    ".codex-test-results",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
}


def allowed(path: Path) -> bool:
    if any(part in IGNORED_PARTS or part.startswith(".") for part in path.parts):
        return False
    # Only source, test drivers and frozen observations belong in a job.
    return path.suffix in {".py", ".mjs"} or (
        path.parts[:2] == ("tests", "fixtures") and path.suffix == ".json"
    )


def build_archive(target: Path) -> None:
    with tarfile.open(target, "w:gz") as archive:
        for relative in ARCHIVE_FILES:
            source = ROOT / relative
            if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(ROOT):
                raise FileNotFoundError(source)
            archive.add(source, arcname=relative, recursive=False)
        for relative in ARCHIVE_DIRS:
            source = ROOT / relative
            for path in source.rglob("*"):
                if not path.is_symlink() and path.is_file() and allowed(path.relative_to(ROOT)):
                    archive.add(path, arcname=path.relative_to(ROOT), recursive=False)


def read_command(client: object, command: str, timeout: int = 30) -> tuple[int, str]:
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)  # type: ignore[attr-defined]
    output = stdout.read().decode("utf-8", "replace")
    error = stderr.read().decode("utf-8", "replace")
    status = stdout.channel.recv_exit_status()
    # Login diagnostics on stderr are not part of the PID or job status protocol.
    return status, output if status == 0 else output + error


def connect(args: argparse.Namespace) -> object:
    for name, value in (("SSH_HOST", args.host), ("SSH_USER", args.user)):
        if not value or not value.strip() or any(c.isspace() or c in "@\x00" for c in value):
            raise SystemExit(f"Set {name} or supply its command line option explicitly.")
    try:
        import paramiko
    except ImportError as exc:  # pragma: no cover
        raise SystemExit("paramiko is required in the local development environment") from exc

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    # VULN-007: never trust an unseen host key; opt in per-run only when needed.
    if os.getenv("ANIPLAYER_TRUST_NEW_HOST") == "1":
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    else:
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
    client.connect(
        args.host,
        username=args.user,
        password=os.getenv("SSH_PASSWORD") or None,
        timeout=15,
    )
    return client


def _python_key(args: argparse.Namespace) -> str:
    return f"aniplayer-tests.{args.user}@{args.host}.python"


def selected_python(args: argparse.Namespace) -> str:
    """Command line and environment overrides always win, including outside Git."""
    if args.remote_python:
        return str(args.remote_python)
    if (ROOT / ".git").exists():
        result = subprocess.run(
            ["git", "config", "--local", "--no-includes", "--get", _python_key(args)],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        if result.returncode == 0:
            return result.stdout.rstrip("\n")
        if result.returncode != 1:
            raise SystemExit("Cannot read the project test interpreter. Set ANIPLAYER_REMOTE_TEST_PYTHON.")
    # Older installations provide a dedicated development venv in /opt.
    return "/opt/ab-bangumi-monitor-workspace/.venv/bin/python"


def check_python(client: object, executable: str, *, legacy_only: bool = False) -> str:
    """Fail before creating a remote job, including when /tmp has been reclaimed."""
    if not executable or executable.startswith("-") or not executable.isprintable():
        raise SystemExit("Invalid interpreter. Set ANIPLAYER_REMOTE_TEST_PYTHON to a Python executable.")
    probe = "import sys; " + ("" if legacy_only else "import pytest; ") + "print('%d.%d.%d' % sys.version_info[:3])"
    status, output = read_command(client, shlex.join([executable, "-I", "-B", "-c", probe]))
    version = output.strip()
    if status or not re.fullmatch(r"\d+\.\d+\.\d+", version) or tuple(map(int, version.split("."))) < (3, 11):
        # The remote shell or package import failure can disclose private configuration.
        raise SystemExit(
            "Remote test interpreter unavailable. Set ANIPLAYER_REMOTE_TEST_PYTHON to a Python 3.11+ "
            "environment with test dependencies and run check before submitting."
        )
    return version


def check_environment(args: argparse.Namespace) -> int:
    if args.remember and not (args.remote_python or "").startswith("/"):
        raise SystemExit("Provide an explicit absolute --remote-python path to remember a test environment.")
    client = connect(args)
    try:
        executable = selected_python(args)
        version = check_python(client, executable)
    finally:
        client.close()  # type: ignore[attr-defined]
    if args.remember:
        subprocess.run(
            ["git", "config", "--local", "--no-includes", _python_key(args), executable], cwd=ROOT, check=True,
        )
        print("Verified interpreter path recorded for this host and account in local Git configuration.")
    print(f"Remote Python {version} can import pytest.")
    return 0


def submit(args: argparse.Namespace) -> int:
    if args.modern_only and args.legacy_only:
        raise SystemExit("--modern-only and --legacy-only are mutually exclusive")
    job_id = uuid.uuid4().hex
    remote_dir = f"{REMOTE_JOB_ROOT}/{job_id}"
    local_archive = Path(tempfile.gettempdir()) / f"aniplayer-tests-{job_id}.tar.gz"
    client = connect(args)
    try:
        executable = selected_python(args)
        check_python(client, executable, legacy_only=args.legacy_only)
        build_archive(local_archive)
        status, output = read_command(client, f"install -d -m 700 {shlex.quote(remote_dir)}")
        if status != 0:
            raise RuntimeError(output.strip() or "cannot create remote test directory")
        sftp = client.open_sftp()  # type: ignore[attr-defined]
        try:
            sftp.put(str(local_archive), f"{remote_dir}/source.tar.gz")
        finally:
            sftp.close()

        python = shlex.quote(executable)
        test_commands: list[str] = []
        if not args.legacy_only:
            test_commands.append(
                f"{python} tools/run_pytest_shards.py --timeout {max(30, args.module_timeout)} "
                f"--completion-grace 5 --pattern {shlex.quote(args.pattern)}"
            )
        if not args.modern_only:
            test_commands.append(f"{python} -m unittest -q test_ab_bangumi_monitor")
        script = "\n".join(
            [
                "#!/bin/bash",
                "set -u",
                "umask 077",
                f"cd {shlex.quote(remote_dir)}",
                'export HOME="$PWD/.home" TMPDIR="$PWD/.tmp"',
                'mkdir -m 700 "$HOME" "$TMPDIR" || exit 1',
                "rc=0",
                "{",
                "  if tar -xzf source.tar.gz; then",
                *[f"    {item} || rc=$?" for item in test_commands],
                "  else rc=1; fi",
                "} >output.log 2>&1",
                "printf '%s\\n' \"$rc\" >exit_code.tmp",
                "mv exit_code.tmp exit_code",
            ]
        )
        sftp = client.open_sftp()  # type: ignore[attr-defined]
        try:
            with sftp.file(f"{remote_dir}/run.sh", "w") as handle:
                handle.write(script)
        finally:
            sftp.close()
        launch_code = (
            "import subprocess; "
            f"log=open({(remote_dir + '/launcher.log')!r},'ab',buffering=0); "
            f"p=subprocess.Popen([{(remote_dir + '/run.sh')!r}],stdin=subprocess.DEVNULL,"
            "stdout=log,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True); "
            f"open({(remote_dir + '/pid')!r},'w').write(str(p.pid)); "
            "print(p.pid)"
        )
        launch = (
            f"chmod 700 {shlex.quote(remote_dir + '/run.sh')} && "
            f"python3 -c {shlex.quote(launch_code)}"
        )
        status, output = read_command(client, launch)
        if status != 0 or not output.strip().isdigit():
            raise RuntimeError(output.strip() or "cannot launch remote test job")
        print(f"Submitted backend test job: {job_id}")
        print(f"Check: python tools/run_remote_backend_tests.py status {job_id}")
        return 0
    finally:
        local_archive.unlink(missing_ok=True)
        client.close()  # type: ignore[attr-defined]


def status(args: argparse.Namespace) -> int:
    if not JOB_ID_PATTERN.fullmatch(args.job_id):
        raise SystemExit("invalid job id")
    remote_dir = f"{REMOTE_JOB_ROOT}/{args.job_id}"
    client = connect(args)
    try:
        quoted = shlex.quote(remote_dir)
        probe = (
            f"test -d {quoted} || exit 44; "
            f"if test -f {quoted}/exit_code; then echo STATE=complete; cat {quoted}/exit_code; "
            f"elif test -f {quoted}/pid && kill -0 $(cat {quoted}/pid) 2>/dev/null; "
            "then echo STATE=running; else echo STATE=failed; fi; "
            f"echo LOG; tail -n {max(5, min(args.tail, 200))} {quoted}/output.log 2>/dev/null || true"
        )
        result, output = read_command(client, probe)
        if result == 44:
            print("Remote test job was not found or was already cleaned up.")
            return 2
        if result != 0:
            raise RuntimeError(output.strip() or "cannot read remote test status")
        print(output.rstrip())
        lines = output.splitlines()
        completed = lines[:1] == ["STATE=complete"]
        exit_code = int(lines[1]) if completed and len(lines) > 1 and lines[1].isdigit() else None
        if args.cleanup:
            if not completed:
                print("Cleanup refused: the job has not completed.")
                return 3
            cleanup = "python3 -c " + shlex.quote(
                f"import shutil; shutil.rmtree({remote_dir!r}, ignore_errors=True)"
            )
            read_command(client, cleanup)
            print("Remote test files cleaned up.")
        if completed:
            return exit_code if exit_code is not None else 1
        return 0 if lines[:1] == ["STATE=running"] else 1
    finally:
        client.close()  # type: ignore[attr-defined]


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser()
    result.add_argument("--host", default=os.getenv("SSH_HOST") or os.getenv("ANIPLAYER_SERVER"))
    result.add_argument("--user", default=os.getenv("SSH_USER"))
    result.add_argument("--remote-python", default=os.getenv("ANIPLAYER_REMOTE_TEST_PYTHON"))
    commands = result.add_subparsers(dest="command", required=True)
    probe = commands.add_parser("check", help="Check the remote Python and pytest without uploading any source")
    probe.add_argument("--remember", action="store_true", help="Record the tested path for this account and host locally")
    probe.set_defaults(handler=check_environment)
    submit_parser = commands.add_parser("submit")
    submit_parser.add_argument("--module-timeout", type=int, default=300)  # 90s 起对重型域模块(images 等)不够, 见 2026-10-07 审查
    submit_parser.add_argument("--pattern", default="test_*.py", help="isolated modern test module glob")
    submit_parser.add_argument("--modern-only", action="store_true")
    submit_parser.add_argument("--legacy-only", action="store_true")
    submit_parser.set_defaults(handler=submit)
    status_parser = commands.add_parser("status")
    status_parser.add_argument("job_id")
    status_parser.add_argument("--tail", type=int, default=40)
    status_parser.add_argument("--cleanup", action="store_true")
    status_parser.set_defaults(handler=status)
    return result


def main() -> int:
    args = parser().parse_args()
    handler: Callable[[argparse.Namespace], int] = args.handler
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
