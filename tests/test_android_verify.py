"""Run the Android verification entry point without a real SDK or Gradle daemon."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools/android-verify.sh"
TASKS = [
    ":shared:jvmTest", ":androidApp:testDebugUnitTest",
    ":androidApp:lintDebug", ":androidApp:assembleDebug",
]

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Bash Android verification entry point")


def _executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


def _run(tmp_path: Path, *, host="Linux", tools=1, java="17", path_java="17", gradle=0, sdk_kind="explicit"):
    project = tmp_path / "project with spaces"
    script = project / "tools" / SCRIPT.name
    script.parent.mkdir(parents=True)
    shutil.copy2(SCRIPT, script)
    sdk = tmp_path / "android sdk"
    if sdk_kind == "default":
        sdk = tmp_path / "Library/Android/sdk"
    platform = sdk / "platforms" / ("android-37" if sdk_kind == "default" else "android-37.0")
    platform.mkdir(parents=True)
    if sdk_kind != "incomplete":
        (platform / "android.jar").touch()
    jdk = tmp_path / "java home"
    commands = tmp_path / "commands"
    _executable(jdk / "bin/java", f'echo "Picked up JAVA_TOOL_OPTIONS" >&2\necho \'openjdk version "{java}"\' >&2')
    _executable(commands / "java", f'echo \'openjdk version "{path_java}"\' >&2')
    _executable(commands / "uname", f"echo {host}")
    _executable(commands / "xcrun", f'echo native >> "$TRACE"\nexit {tools}')
    _executable(project / "android/gradlew", f'printf "%s\\n" "$@" >> "$TRACE"\nexit {gradle}')
    trace = tmp_path / "tasks"
    trace.touch()
    result = subprocess.run(
        ["bash", str(script)], cwd=tmp_path, timeout=10, capture_output=True, text=True, check=False,
        env={"HOME": str(tmp_path), "PATH": f"{commands}:{os.defpath}", "JAVA_HOME": str(jdk),
             "ANDROID_HOME": "" if sdk_kind == "default" else str(sdk), "TRACE": str(trace)},
    )
    return result.returncode, trace.read_text().splitlines()


def test_runner_can_be_invoked_directly():
    assert SCRIPT.stat().st_mode & 0o100


@pytest.mark.parametrize(("host", "tools"), [("Darwin", 0), ("Darwin", 1), ("Linux", 1)])
def test_verification_scope_is_independent_of_the_build_host(tmp_path, host, tools):
    assert _run(tmp_path, host=host, tools=tools) == (0, TASKS)


def test_validate_the_jdk_used_by_gradle_instead_of_an_unrelated_path_entry(tmp_path):
    assert _run(tmp_path, path_java="11") == (0, TASKS)


def test_invalid_gradle_jdk_stops_before_gradle(tmp_path):
    assert _run(tmp_path, java="11") == (1, [])


def test_gradle_failure_reaches_the_caller(tmp_path):
    status, tasks = _run(tmp_path, gradle=27)
    assert status == 27
    assert tasks[0] == TASKS[0]


def test_finds_platform_in_user_sdk_from_a_fresh_worktree(tmp_path):
    assert _run(tmp_path, sdk_kind="default") == (0, TASKS)


def test_empty_platform_directory_is_not_an_installed_sdk(tmp_path):
    assert _run(tmp_path, sdk_kind="incomplete") == (1, [])
