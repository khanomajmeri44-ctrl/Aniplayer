"""Controlled observations shared by original captures and the subtitle domain."""
from __future__ import annotations

import gzip
import io
import math
import zipfile
from pathlib import Path
from typing import Any

EXPORTS = (
    "ffmpeg_filter_path", "ffmpeg_text_subtitle_filter", "ffmpeg_subtitle_timeline_chain",
    "subtitle_vtt_is_usable", "safe_subtitle_upload_name", "parse_subtitle_time", "format_vtt_time",
    "subtitle_vtt_settings", "adjust_vtt_for_player", "subtitle_player_timeline_offset",
    "ass_alignment_settings", "ass_inline_alignment", "ass_font_is_vertical", "ass_inline_writing_mode",
    "ass_color_to_css", "ass_bool", "ass_style_settings", "ass_inline_style_settings", "clean_ass_text",
    "read_subtitle_text", "srt_to_vtt", "sbv_to_vtt", "microdvd_to_vtt", "mpl2_to_vtt", "lrc_to_vtt",
    "sami_to_vtt", "ttml_to_vtt", "ass_to_vtt", "subtitle_file_to_vtt", "extract_subtitle_archive",
)

ASS = r"""[Script Info]
PlayResX: 1280
PlayResY: 720
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, Bold, Italic, Alignment
Style: Default,@微软雅黑,36,&H0000FF00,-1,0,8
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:03.10,0:00:05.00,Default,,0,0,0,,{\an3\pos(900,600)\fn@宋体\fs42\c&H112233&\b0\i1}甲\N乙 &amp;
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\p1}m 0 0 l 1 1
Dialogue: 0,0:00:00.10,0:00:01.00,Missing,,0,0,0,,普通,逗号
Dialogue: 0,0:00:06.00,0:00:05.00,Default,,0,0,0,,倒序
"""
SRT = "\ufeff1\r\n00:00:01,200 --> 00:00:03,000\r\n你好\r\n第二行\r\n\r\n2\r\n00:00:04,000 --> 00:00:03,000\r\ninvalid\r\n"
VTT = "WEBVTT\n\nNOTE keep me\n\ncue-1\n00:00:01.200 --> 00:00:03.000 line:92% position:50% size:100% x-color:%2300ff00\n你好\n\n00:00:04.000 --> 00:00:04.000\ninvalid\n"


def observations(module: Any, root: Path) -> list[dict[str, Any]]:
    root.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []

    def normalized(value: Any) -> Any:
        if isinstance(value, float) and not math.isfinite(value):
            return {"nonfinite": str(value)}
        if isinstance(value, bytes):
            return {"bytes_hex": value.hex()}
        if isinstance(value, Path):
            return str(value).replace(str(root), "<ROOT>")
        if isinstance(value, str):
            return value.replace(str(root), "<ROOT>")
        if isinstance(value, (list, tuple)):
            return [normalized(item) for item in value]
        if isinstance(value, dict):
            return {key: normalized(item) for key, item in value.items()}
        return value

    def record(name: str, *args: Any, **kwargs: Any) -> None:
        row = {"function": name, "args": normalized(args), "kwargs": normalized(kwargs)}
        try:
            row["result"] = normalized(getattr(module, name)(*args, **kwargs))
        except Exception as error:
            row["error"] = {"type": type(error).__name__, "message": normalized(str(error))}
        rows.append(row)

    for value in ["0:01", "1:02.3", "01:02:03,045", "100:59:59.999", "00:60:00", "00:00:60", "bad", "", None]:
        record("parse_subtitle_time", value)
    for value in [0, -2, 1.2345, 3600.001, None]:
        record("format_vtt_time", value)
    for value in [VTT, "webvtt\n\n00:01.000 --> 00:02.000\nx", "WEBVTT", SRT, None]:
        record("subtitle_vtt_is_usable", value)
    record("subtitle_vtt_settings")
    record("subtitle_vtt_settings", line=-10, position=150, align="end", size=300, color="#abcdef", font="宋体\x01", bold=True, italic=True, region="top", writing="vertical-rl")
    record("subtitle_vtt_settings", line=float("nan"), position=float("inf"), size="bad", color="red", font=" x " * 50, align="bad", region="bad", writing="bad")
    for offset in [-5, 0, 1.5, float("nan"), "bad"]:
        record("adjust_vtt_for_player", VTT, offset, 20, 130)
    record("adjust_vtt_for_player", VTT.replace("\n", "\r\n"), -120)
    for offset, start in [(1.5, 120), (-100, -1), (10, 100000), (None, None), (float("inf"), "bad")]:
        record("subtitle_player_timeline_offset", offset, start)
    for value in [*range(1, 10), 0, "bad", None]:
        record("ass_alignment_settings", value)
    for value in [r"{\an7\pos(1,2)}", r"\an0", ""]:
        record("ass_inline_alignment", value)
    for value in ["@宋体", "宋体", None]:
        record("ass_font_is_vertical", value)
    for value in [r"{\fn@宋体}", r"\writingmode", r"\VERT", r"\fnArial", ""]:
        record("ass_inline_writing_mode", value)
    for value in ["&H112233&", "&HFF112233", "255", "0", "bad", None]:
        record("ass_color_to_css", value)
    for value in ["", "0", "1", "-1", "2", None]:
        record("ass_bool", value)
    record("ass_style_settings", {"fontname": "@微软雅黑", "fontsize": "36", "primarycolour": "&HFF112233", "bold": "-1", "italic": "0", "alignment": "9"}, 720)
    record("ass_style_settings", {"fontsize": "bad", "alignment": "bad"})
    for value in [r"{\an7\pos(100,10)\fn@宋体\fs48\1c&H112233&\b-1\i0}", r"{\move(100,400,800,900)\vert}", r"{\pos(1..2,2)\fs1..2}", ""]:
        record("ass_inline_style_settings", value, 1280, 720)
    for value in [r"{\b1}甲\N乙\h&lt;x&gt;", r"{\p1}m 0 0", "<b>bold</b>&amp;", ""]:
        record("clean_ass_text", value)
    for name, values in {
        "srt_to_vtt": [SRT, "bad", "00:01.000 --> 00:02.000\n甲"],
        "sbv_to_vtt": ["0:00:01.200,0:00:03.000\n甲\n乙\n\n0:00:04,0:00:03\nbad", "bad"],
        "microdvd_to_vtt": ["{1}{1}25\n{25}{50}甲|乙 &amp;\n{100}{50}bad", "{24}{48}甲", "bad"],
        "mpl2_to_vtt": ["[10][30]甲|乙 &amp;\n[30][20]bad", "bad"],
        "lrc_to_vtt": ["[00:01.20][00:02.000]甲\n[00:02]乙\n[99:99]外", "bad"],
        "sami_to_vtt": ["<SAMI><BODY><SYNC Start=1000><P>甲<br>乙<SYNC Start='3000'><p>&nbsp;<SYNC Start=4000><p>丙</BODY></SAMI>", "bad"],
        "ttml_to_vtt": ["<tt xmlns='urn:ttml'><body><p begin='1000ms' dur='2s'>甲<br/>乙</p><p begin='1m' end='1:02.000'>丙</p></body></tt>", "<bad", "<!DOCTYPE tt [<!ENTITY x 'attack'>]><tt>&x;</tt>"],
        "ass_to_vtt": [ASS, "[Events]\nDialogue: 0,0:00:01,0:00:02,Default,,0,0,0,,甲", "bad"],
    }.items():
        for value in values:
            record(name, value)
    for encoding in ["utf-8-sig", "utf-16", "gb18030", "big5", "shift_jis", "latin-1"]:
        path = root / f"encoding-{encoding}.srt"
        text = "日本語" if encoding == "shift_jis" else "café" if encoding == "latin-1" else "中文"
        path.write_bytes(("1\n00:00:01,000 --> 00:00:02,000\n" + text).encode(encoding))
        record("read_subtitle_text", path)
    for suffix, body in [(".srt", SRT), (".ass", ASS), (".ssa", ASS), (".vtt", VTT), (".vtt", "00:01.000 --> 00:02.000\n甲"), (".sbv", "0:00:01,0:00:02\n甲"), (".sub", "{1}{1}25\n{25}{50}甲"), (".mpl2", "[10][20]甲"), (".lrc", "[00:01]甲"), (".smi", "<SYNC Start=1000><p>甲"), (".sami", "<SYNC Start=1000><p>甲"), (".ttml", "<tt><p begin='1s' dur='1s'>甲</p></tt>"), (".dfxp", "<tt/>"), (".txt", "bad")]:
        path = root / ("input" + suffix)
        path.write_text(body, encoding="utf-8")
        record("subtitle_file_to_vtt", path)
    video = root / "番剧 E01.mkv"
    for filename in ["episode.CHS.SRT", "../sub.ass", "番剧 E01.chs.srt", "../../x.txt", ".srt", "a<>?.SSA", "a" * 100 + ".srt"]:
        record("safe_subtitle_upload_name", video, filename)
    path = Path("C:/media/a'b,[x]\\sub.ass")
    record("ffmpeg_filter_path", path)
    for codec, ordinal in [("ass", None), (".SSA", None), ("srt", None), ("ass", 2), (None, -3)]:
        record("ffmpeg_text_subtitle_filter", path, Path("C:/fonts"), codec, 1920, 1080, ordinal)
    for start in [0, 0.0004, 120.25, -1, "bad"]:
        record("ffmpeg_subtitle_timeline_chain", "ass=trusted", "scale=720:-2", start)
    record("extract_subtitle_archive", SRT.encode(), "download.bin")
    # gzip.compress(mtime=0) delegates the OS header byte to platform zlib on
    # some Python versions. GzipFile owns a stable header for the same input.
    compressed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", mtime=0, fileobj=compressed) as handle:
        handle.write(SRT.encode())
    record("extract_subtitle_archive", compressed.getvalue(), "download.srt")
    for entries in [{"en.srt": b"english", "nested/zh.ass": b"chinese", "short.ch.srt": b"short"}, {"../outside.srt": b"safe-name"}, {"empty.txt": b"unsupported"}]:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name, data in entries.items():
                archive.writestr(zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0)), data)
        record("extract_subtitle_archive", output.getvalue(), "download.bin")
    record("extract_subtitle_archive", b"PKinvalid", "download.srt")
    assert set(EXPORTS) == {row["function"] for row in rows}
    return rows
