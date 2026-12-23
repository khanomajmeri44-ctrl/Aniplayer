#!/usr/bin/env python3
"""i18n 门禁(B1 引入,作用域模式):展示位硬编码检测。

设计(对应批准计划 B1 门禁条款):
- B1 只卡「已迁移文件 + 新增违规」:tools/i18n_scope.json 记录每批迁移
  清单;B7 切换 --all 清存量。目录键位对齐/占位符一致性由前端 vitest
  (tsc Record 静态 + protocol.test.ts)与后端 pytest(test_i18n_catalog.py)
  承担,本脚本只做展示位扫描。
- 检测面:非测试前端文件中 JSX 文本子节点与常见展示属性
  (label/title/hint/placeholder/aria-label/aria-placeholder/alt/summary/
  eyebrow 文案位)不得出现字符串字面量以外的硬编码展示文本——既抓残留
  中/日文,也抓硬编码英文。白名单:数字、标点、品牌名词(GLOSSARY)、
  纯符号与 URL/class 名。
- 非目标:注释、测试文件、i18n 目录数据文件、既有未迁移页面(作用域外)。

用法:
  python tools/check_i18n.py            # 作用域模式(读 tools/i18n_scope.json)
  python tools/check_i18n.py --all      # 全量模式(B7 起使用)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FRONTEND_SRC = REPO / "frontend" / "src"
SCOPE_FILE = REPO / "tools" / "i18n_scope.json"

# 展示位属性(props)——这些属性的字符串字面量是 UI 文案。
DISPLAY_PROPS = (
    "label", "title", "hint", "placeholder", "aria-label", "aria-placeholder",
    "alt", "summary", "description", "eyebrow",
)
# 白名单字面量(品牌/符号/数字/单位),正则匹配。
ALLOW_LITERAL = re.compile(
    r"^(?:[0-9%.:/、，。·—\-+×…~!?！？＝=<>{}()\[\] ]+"
    r"|AniPlayer|小寻|qBittorrent|qB(?:ittorrent)?|Mikan|Bangumi|bgm\.tv|TMDB|tmdb"
    r"|OpenSubtitles|PikPak|Quark|OpenList|dandanplay|弹弹play|mihomo|SMB|RSS|APK"
    r"|AI|ASR|GPU|CPU|NVIDIA|NVDEC|CUDA|WebDAV|SMTP|SSO|HTTP[S]?|URL|API|JSON"
    r"|GLM|ffmpeg|FFprobe|hls|HLS|VTT|ASS|SRT|NFO|SHA-?256|MiB|GiB|MB|GB|kbps|Mbps"
    r"|Background Jobs|.{0,3})$",
    re.IGNORECASE,
)
# 检测任何 CJK 字符(含日文汉字)出现在展示位字面量中。
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
# JSX 文本子节点中的字面量(非 {表达式})。
JSX_TEXT = re.compile(r">(?! *\{)[^<>{}]+<")


def in_scope_files(all_mode: bool) -> list[Path]:
    if all_mode:
        return [
            path for path in FRONTEND_SRC.rglob("*.[jt]sx")
            if ".test." not in path.name and "/i18n/" not in str(path)
        ]
    if not SCOPE_FILE.exists():
        return []
    scope = json.loads(SCOPE_FILE.read_text(encoding="utf-8"))
    paths = []
    for entry in scope.get("frontend_migrated", []):
        base = FRONTEND_SRC / entry
        if base.is_file():
            paths.append(base)
        elif base.is_dir():
            paths.extend(p for p in base.rglob("*.[jt]sx") if ".test." not in p.name)
    return paths


def strip_comments(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", source)


def check_file(path: Path) -> list[str]:
    problems: list[str] = []
    code = strip_comments(path.read_text(encoding="utf-8"))
    for lineno, line in enumerate(code.split("\n"), start=1):
        # 1) 展示属性的字面量值。
        for prop in DISPLAY_PROPS:
            for match in re.finditer(rf"{prop}=(?:\"([^\"]+)\"|'([^']+)')", line):
                literal = match.group(1) or match.group(2) or ""
                if not literal.strip():
                    continue
                if CJK.search(literal):
                    problems.append(f"{path.relative_to(REPO)}:{lineno} 展示属性 {prop} 含硬编码 CJK 文案: {literal!r}")
                elif not ALLOW_LITERAL.match(literal.strip()) and re.search(r"[A-Za-z]{3,}\s+[a-z]{2,}", literal):
                    problems.append(f"{path.relative_to(REPO)}:{lineno} 展示属性 {prop} 疑似硬编码英文文案: {literal!r}")
        # 2) JSX 文本子节点(同一行内的 >文本< 片段)。
        if "<" in line and ">" in line:
            for chunk in JSX_TEXT.findall(line):
                text = chunk.strip().lstrip(">").rstrip("<").strip()
                if not text or not CJK.search(text):
                    continue
                if not ALLOW_LITERAL.match(text):
                    problems.append(f"{path.relative_to(REPO)}:{lineno} JSX 文本含硬编码 CJK: {text!r}")
    return problems


def main() -> int:
    # B7(2026-12-16 全量覆盖批)起默认全量;--scope 保留过渡期作用域模式。
    all_mode = "--scope" not in sys.argv
    files = in_scope_files(all_mode)
    if not files:
        print("check_i18n: 作用域为空（无已迁移文件），跳过")
        return 0
    problems: list[str] = []
    for path in files:
        problems.extend(check_file(path))
    if problems:
        print(f"check_i18n: {len(problems)} 处展示位硬编码违规")
        for item in problems:
            print("  -", item)
        return 1
    print(f"check_i18n: 通过（{len(files)} 个文件，{'全量' if all_mode else '作用域'}模式）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
