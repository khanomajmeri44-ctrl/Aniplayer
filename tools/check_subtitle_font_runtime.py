"""Exercise actual libass CJK fallback in the packaged runtime, without media/state."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-image", action="store_true")
    args = parser.parse_args()
    # The authored family from the failing production sample is deliberately
    # absent: glyph fallback must work without rewriting the authored style.
    fixture = """[Script Info]
ScriptType: v4.00+
PlayResX: 848
PlayResY: 480
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,方正卡通简体,32,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,2,20,20,30,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,中文简体 繁體字幕 日本語かなカナ 한글
"""
    with tempfile.TemporaryDirectory(prefix="aniplayer-font-smoke-") as directory:
        subtitle = Path(directory) / "fixture.ass"
        subtitle.write_text(fixture, encoding="utf-8")
        process = subprocess.run([
            "ffmpeg", "-hide_banner", "-nostdin", "-f", "lavfi", "-i", "color=c=black:s=848x480:d=1",
            "-vf", f"ass={subtitle}", "-frames:v", "1", "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1",
        ], capture_output=True, timeout=30)
    log = process.stderr.decode("utf-8", "replace")
    missing = [line for line in log.splitlines() if "failed to find any fallback with glyph" in line or "Error" in line]
    result = {"ok": process.returncode == 0 and not missing and process.stdout.startswith(b"\x89PNG"),
              "ffmpeg_exit": process.returncode, "missing_glyph_errors": len(missing),
              "render_sha256": hashlib.sha256(process.stdout).hexdigest(),
              "font_selection": [line for line in log.splitlines() if "fontselect:" in line]}
    if args.include_image:
        result["image_base64"] = base64.b64encode(process.stdout).decode("ascii")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
