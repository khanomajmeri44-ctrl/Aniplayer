from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from subtitle_rules_parity_scenarios import ASS, EXPORTS, VTT, observations

ROOT = Path(__file__).resolve().parents[1]


def test_142_actual_original_observations_and_every_export(tmp_path):
    from ab_monitor.playback import subtitle_rules

    expected = json.loads((ROOT / "tests/fixtures/subtitle_rules_original.json").read_text())
    assert len(expected) == 142
    assert observations(subtitle_rules, tmp_path) == expected
    assert set(EXPORTS) == {row["function"] for row in expected}


def test_independent_child_refuses_old_core_import_and_reads_without_writes(tmp_path):
    script = '''import hashlib,importlib.abc,json,sys
from pathlib import Path
class Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self,name,*args):
        if name in {'ab_bangumi_monitor','ab_monitor_legacy_core'}:
            raise AssertionError('legacy import '+name)
sys.meta_path.insert(0,Refuse())
from ab_monitor.playback import subtitle_rules as rules
source=Path(sys.argv[1]);path=Path(sys.argv[2])
assert Path(rules.__file__).resolve()==source/'backend/ab_monitor/playback/subtitle_rules.py'
before=hashlib.sha256(path.read_bytes()).hexdigest()
for _ in range(100):
    assert '你好' in rules.subtitle_file_to_vtt(path)
assert hashlib.sha256(path.read_bytes()).hexdigest()==before
assert not {'ab_bangumi_monitor','ab_monitor_legacy_core'} & sys.modules.keys()
print(json.dumps({'reads':100,'source_unchanged':True,'legacy_loaded':False}))
'''
    path = tmp_path / "subtitle.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\n你好\n")
    child = subprocess.run(
        [sys.executable, "-c", script, str(ROOT), str(path)], cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "backend")}, capture_output=True, text=True, timeout=30,
    )
    assert child.returncode == 0, child.stderr
    assert json.loads(child.stdout) == {"reads": 100, "source_unchanged": True, "legacy_loaded": False}


def test_seek_offsets_preserve_authored_positions_and_drop_pre_seek_cues():
    from ab_monitor.playback import subtitle_rules as rules

    value = rules.adjust_vtt_for_player(
        VTT, rules.subtitle_player_timeline_offset(-1, 2), line=20, size=130,
    )
    assert "你好" not in value
    assert "NOTE keep me" in value
    value = rules.adjust_vtt_for_player(VTT, -2, line=20, size=130)
    assert "00:00:00.000 --> 00:00:01.000" in value
    assert "position:50%" in value and "x-color:%2300ff00" in value
    assert "line:20% size:130%" in value and "line:92%" not in value


def test_ass_preview_and_libass_paths_keep_separate_existing_semantics():
    from ab_monitor.playback import subtitle_rules as rules

    value = rules.ass_to_vtt(ASS)
    assert "甲\n乙 &" in value and "m 0 0" not in value
    assert "x-writing:vertical-rl" in value and "x-color:%23332211" in value
    filter_value = rules.ffmpeg_text_subtitle_filter(Path("source.ass"), Path("fonts"), "ass", 1280, 720)
    assert filter_value == "ass='source.ass':fontsdir='fonts':original_size=1280x720:shaping=complex"
    assert rules.ffmpeg_subtitle_timeline_chain(filter_value, "scale=720:-2", 120) == (
        "setpts=PTS+120.000/TB," + filter_value + ",setpts=PTS-120.000/TB,scale=720:-2"
    )


def test_ttml_rejects_dtd_entities_without_file_or_network_access():
    from ab_monitor.playback import subtitle_rules as rules

    with pytest.raises(ValueError, match="DTD"):
        rules.ttml_to_vtt("<!DOCTYPE tt [<!ENTITY x SYSTEM 'file:///private'>]><tt>&x;</tt>")


def _checker():
    spec = importlib.util.spec_from_file_location("b33_boundaries", ROOT / "tools/check_legacy_boundaries.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gate_requires_each_fixed_facade_and_rejects_duplicate_assignment(tmp_path):
    checker = _checker()
    source = (ROOT / "ab_bangumi_monitor.py").read_text()
    path = tmp_path / "ab_bangumi_monitor.py"
    assert checker.subtitle_rules_ownership_violations(ROOT) == []
    removed = ast.parse(source)
    removed.body = [node for node in removed.body if not (isinstance(node, ast.FunctionDef) and node.name in EXPORTS)]
    for mutation in (
        source.replace("return _subtitle_rules.ass_to_vtt(text)", "return 'WEBVTT\\n'", 1),
        source + "\nass_to_vtt = lambda text: text\n",
        source.replace("def ass_to_vtt(text: str)", "def abandoned_ass_to_vtt(text: str)", 1),
        ast.unparse(removed),
    ):
        path.write_text(mutation)
        assert checker.subtitle_rules_ownership_violations(tmp_path)


@pytest.mark.parametrize("expression", [
    "legacy.ass_to_vtt(text)",
    "helper = legacy.adjust_vtt_for_player\nhelper(text)",
    "getattr(legacy, 'ass_' + 'to_vtt')(text)",
    "operator.attrgetter('subtitle_file_to_vtt')(legacy)(path)",
])
def test_gate_rejects_subtitle_rule_bindings_inside_composition_root(tmp_path, expression):
    checker = _checker()
    path = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    path.parent.mkdir(parents=True)
    source = "def build_runtime():\n" + "\n".join("    " + line for line in expression.splitlines())
    found = checker.find_violations(path, tmp_path, source)
    assert any("subtitle rule binding" in value for value in found), found


def test_original_capture_refuses_new_facades(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools/subtitle_rules_parity_capture.py"), "--source-root", str(ROOT),
         "--output", str(tmp_path / "refused.json")], cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert not (tmp_path / "refused.json").exists()


def test_conversion_never_changes_file(tmp_path):
    from ab_monitor.playback import subtitle_rules as rules

    path = tmp_path / "title.ass"
    path.write_text(ASS)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    for _ in range(10):
        assert "甲" in rules.subtitle_file_to_vtt(path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_srt_empty_timeline_side_skips_block_instead_of_indexerror():
    """回归: 手编/OCR 字幕的时间轴空侧("00:00:01,000 --> " 尾随空格)曾令
    ''.split()[0] 抛 IndexError, 穿透本地字幕播放与上传校验链路(调用方
    except 只捕 ValueError/OSError)。畸形块应整块跳过, 合法块不受影响。"""
    from ab_monitor.playback.subtitle_rules import srt_to_vtt

    malformed = (
        "00:00:01,000 --> \n空结束侧\n\n"
        "2\n00:00:01,000 --> 00:00:02,000\n好的\n"
    )
    value = srt_to_vtt(malformed)
    assert value.startswith("WEBVTT")
    assert "好的" in value
    assert "空结束侧" not in value


def test_srt_inline_ass_alignment_becomes_vtt_cue_settings():
    """内封/外挂 SRT 带着 ASS 行内 \an 排位(Netflix WEB-DL 的顶部注释/歌词):
    转换必须把排位映射成 VTT cue 设置, 而不是把标记当字幕文本输出。"""
    from ab_monitor.playback.subtitle_rules import srt_to_vtt

    text = (
        "1\n00:00:06,006 --> 00:00:11,928\n{\\an8}（即将开始！）\n\n"
        "2\n00:00:26,067 --> 00:00:27,610\n普通对白\n\n"
        "3\n00:01:00,000 --> 00:01:02,000\n{\\an7\\pos(10,20)\\c&H112233&}左上注释\n\n"
        "4\n00:01:03,000 --> 00:01:04,000\n{\\an2}底部对白\n"
    )
    value = srt_to_vtt(text)
    cues = [block for block in value.split("\n\n") if "-->" in block]
    assert "{\\" not in value and "}" not in value
    assert cues[0].splitlines()[0].endswith("line:5% position:50% align:center x-region:top")
    assert cues[0].endswith("（即将开始！）")
    # 无排位标记的对白不加 cue 设置, 保持原来的纯文本 cue。
    assert cues[1].splitlines()[0] == "00:00:26.067 --> 00:00:27.610"
    assert cues[1].endswith("普通对白")
    assert cues[2].splitlines()[0].endswith("line:5% position:18% align:start x-region:top")
    assert cues[3].splitlines()[0].endswith("line:92% position:50% align:center x-region:bottom")


def test_srt_inline_ass_markup_strips_markup_but_keeps_dialogue():
    """覆写块(斜体/颜色/定位)、ASS 硬换行与矢量绘图都不能以字面文本漏进 VTT。"""
    from ab_monitor.playback.subtitle_rules import srt_to_vtt

    text = (
        "1\n00:00:01,000 --> 00:00:02,000\n{\\i1}斜体{\\i0}与{\\c&H00FF00&}彩色\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\n第一行\\N第二行\\h尾\n\n"
        "3\n00:00:05,000 --> 00:00:06,000\n{\\p1}m 0 0 l 1 1\n\n"
        "4\n00:00:07,000 --> 00:00:08,000\n<i>保留支持的斜体标签</i>\n\n"
        "5\n00:00:09,000 --> 00:00:10,000\n{\\an5\\move(1,2,3,4)}中间注释\n"
    )
    value = srt_to_vtt(text)
    assert "{" not in value and "}" not in value and "\\" not in value
    assert "斜体与彩色" in value
    assert "第一行\n第二行 尾" in value
    # 纯矢量绘图 cue 丢弃, 否则坐标路径会当字幕显示。
    assert "m 0 0" not in value
    assert "<i>保留支持的斜体标签</i>" in value
    assert "line:50% position:50% align:center x-region:middle" in value


def test_srt_alignment_survives_viewer_bottom_style_render():
    """观看端把字幕行位调到最底(line=95)时, 顶部注释仍保持顶部:
    排位信息必须存在于 cue 设置里, 而不是被样式重写拉到底部。"""
    from ab_monitor.playback import subtitle_rules as rules

    srt = "1\n00:00:01,000 --> 00:00:02,000\n{\\an8}顶部注释\n\n2\n00:00:03,000 --> 00:00:04,000\n对白\n"
    value = rules.adjust_vtt_for_player(
        rules.srt_to_vtt(srt), rules.subtitle_player_timeline_offset(0, 0), line=95.0, size=115.0,
    )
    first, second = [block for block in value.split("\n\n") if "-->" in block]
    assert "line:5%" in first and "x-region:top" in first
    assert "line:95%" in second
