"""2026-12-03 稳定性审查: 条目封面缩放的 ffmpeg 子进程必须带 -nostdin。

不带 -nostdin 时 ffmpeg 会继承父进程 stdin; 在受管传输/管道环境下可能
吞掉上游字节或被 stdin 上的数据卡住(其余 ffmpeg 调用点已带此旗标,
本点是 2026-11-30 审查 F-11 的最后一处缺口)。
"""

from ab_monitor.agents import builtin_tools


class _FakeCovers:
    def prefetch(self, remote_url: str) -> bool:
        return True

    def image_path(self, remote_url: str) -> str:
        return "/tmp/cover.jpg"

    def ffmpeg_path(self) -> str:
        return "ffmpeg"


class _FakeResult:
    returncode = 0
    stdout = b"\xff\xd8fake-jpeg"


def test_subject_cover_ffmpeg_uses_nostdin(monkeypatch) -> None:
    captured: dict[str, list[str]] = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = list(argv)
        return _FakeResult()

    monkeypatch.setattr(builtin_tools.subprocess, "run", fake_run)
    url = builtin_tools._subject_cover_data_url(_FakeCovers(), "https://example/cover.jpg")
    assert url.startswith("data:image/jpeg;base64,")
    assert captured["argv"][0] == "ffmpeg"
    assert "-nostdin" in captured["argv"]
