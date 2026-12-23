from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.agents.builtin_tools import SearchWebTool
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.agents.ui_schema import normalize_ui_document
from ab_monitor.agents.visual_tools import SearchImagesTool
from ab_monitor.aisubs.subtitle_output import (
    DYNAMIC_AI_ASS_MARKER,
    build_bilingual_ass,
    is_dynamic_ai_ass,
    restyle_ai_ass,
)
from ab_monitor.domain.schemas import SongSubtitleStyleSettings, SubtitleStyleSettings
from ab_monitor.integrations.model_client import OpenAICompatClient, base_url_supports_native_search
from ab_monitor.playback.subtitle_rules import adjust_vtt_for_player, ass_to_vtt


def test_native_search_provider_detection_and_strict_mcp_gating() -> None:
    assert base_url_supports_native_search("https://dashscope.aliyuncs.com/compatible-mode/v1") is True
    assert base_url_supports_native_search("https://dashscope-intl.aliyuncs.com/compatible-mode/v1") is True
    assert base_url_supports_native_search("https://open.bigmodel.cn/api/coding/paas/v4") is False
    assert base_url_supports_native_search("https://api.deepseek.com/v1") is False

    class FakeNonSearchClient(OpenAICompatClient):
        def __init__(self) -> None:
            super().__init__(
                {
                    "ai": {
                        "enabled": True,
                        "api_key": "glm-key",
                        "model": "glm-4.7",
                        "base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
                    }
                }
            )
            self.called = False

        def _request_chat(self, body: dict[str, Any], timeout: float = 45) -> dict[str, Any]:
            self.called = True
            return {"choices": [{"message": {"content": '{"results":[]}'}}]}

    client = FakeNonSearchClient()
    assert client.supports_native_search() is False
    with pytest.raises(ValueError, match="不支持原生联网搜索"):
        client.chat_json([{"role": "user", "content": "冬季新番"}], enable_search=True, require_search=True)
    assert client.called is False

    runtime = SimpleNamespace(research=SimpleNamespace(model=lambda: client))
    service = SimpleNamespace(mcp=SimpleNamespace(glm_web_search=lambda *_a, **_kw: None))
    ctx = AgentToolContext(runtime=runtime, seen={}, service=service)  # type: ignore[arg-type]

    web_res = SearchWebTool(lambda v, lim: str(v or "")[:lim]).execute({"query": "冬季新番"}, ctx)
    assert web_res["ok"] is False
    assert "联网搜索未启用" in web_res["error"]
    assert client.called is False

    img_res = SearchImagesTool(lambda v, lim: str(v or "")[:lim]).execute({"query": "芙莉莲"}, ctx)
    assert img_res["ok"] is False
    assert "不支持原生联网图片搜索" in img_res["error"]
    assert client.called is False


def test_ui_schema_recovers_bare_each_paths_and_rejects_blank_shells() -> None:
    bare_each_doc = {
        "version": 1,
        "title": "2026 冬季新番速览",
        "state": {"animes": [{"title": "药屋少女的呢喃 第三季", "score": "8.8"}]},
        "root": {
            "type": "card_grid",
            "children": [
                {
                    "type": "anime_card",
                    "each": {"items": "animes", "as": "item"},
                    "props": {"title": "{{ item.title }}", "subtitle": "{{ item.score }}"},
                }
            ],
        },
    }
    normalized = normalize_ui_document(bare_each_doc)
    assert normalized["root"]["type"] == "grid"
    assert normalized["root"]["children"][0]["type"] == "card"
    assert normalized["root"]["children"][0]["each"]["items"] == "{{ animes }}"

    # Inline list in each.items is lifted cleanly into state.
    inline_doc = {
        "version": 1,
        "title": "内联列表",
        "root": {
            "type": "stack",
            "items": [
                {
                    "type": "card",
                    "each": {"items": [{"name": "边缘行者 2"}], "as": "row"},
                    "props": {"title": "{{ row.name }}"},
                }
            ],
        },
    }
    inline_norm = normalize_ui_document(inline_doc)
    assert "eachItems1" in inline_norm["state"]
    assert inline_norm["root"]["children"][0]["each"]["items"] == "{{ eachItems1 }}"

    # JS method calls inside each.items must fail fast with a correction hint.
    with pytest.raises(ValueError, match="不支持 JS 方法调用"):
        normalize_ui_document({
            "version": 1,
            "title": "错误方法",
            "state": {"animes": [{"title": "A"}]},
            "root": {
                "type": "grid",
                "children": [
                    {"type": "card", "each": {"items": "{{ animes.slice(0, 3) }}", "as": "a"}, "props": {"title": "{{ a.title }}"}}
                ],
            },
        })

    # Empty shell container (all unknown children dropped) must fail validation instead of returning ok=True.
    with pytest.raises(ValueError, match="缺少可渲染内容"):
        normalize_ui_document({
            "version": 1,
            "title": "空盒子",
            "root": {
                "type": "grid",
                "children": [{"type": "totally_unknown_widget", "props": {"foo": "bar"}}],
            },
        })

    # each.items referencing a missing or empty state array must be rejected.
    with pytest.raises(ValueError, match="不存在或为空数组"):
        normalize_ui_document({
            "version": 1,
            "title": "空数组",
            "state": {"animes": []},
            "root": {
                "type": "grid",
                "children": [{"type": "card", "each": {"items": "{{ animes }}", "as": "a"}, "props": {"title": "{{ a.title }}"}}],
            },
        })


def test_song_style_schema_supports_all_positions_line_spacing_and_translation_italic() -> None:
    for pos in ("top", "top-left", "top-right", "left-vertical", "right", "right-vertical", "bottom"):
        model = SongSubtitleStyleSettings(
            position=pos,  # type: ignore[arg-type]
            line_spacing=1.65,
            italic=True,
            italic_translation=True,
        )
        assert model.position == pos
        assert model.line_spacing == 1.65
        assert model.italic_translation is True

    full = SubtitleStyleSettings(
        op_style=SongSubtitleStyleSettings(position="left-vertical", line_spacing=1.5, italic_translation=True),
        ed_style=SongSubtitleStyleSettings(position="right", line_spacing=1.8, italic=False),
        lyric_style=SongSubtitleStyleSettings(position="top-left", line_spacing=1.2, italic_translation=True),
    )
    assert full.op_style and full.op_style.position == "left-vertical"


def test_dynamic_ai_ass_renders_differently_per_account_without_touching_legacy() -> None:
    cues = [
        {"id": "1", "start": 10.0, "end": 14.0, "text": "最初で最後の願い", "role": "op"},
        {"id": "2", "start": 30.0, "end": 34.0, "text": "これが僕らの星空だ", "role": ""},
    ]
    translations = {
        "1": "最初亦是最后的祈愿",
        "2": "这正是我们寻找的星空",
    }
    canonical_ass = build_bilingual_ass(cues, translations, title="测试番剧", style_prefs=None)
    assert DYNAMIC_AI_ASS_MARKER in canonical_ass
    assert is_dynamic_ai_ass(canonical_ass) is True

    account_a = {
        "text_color": "#FFE89E",
        "italic": True,
        "op_style": {
            "position": "left-vertical",
            "line_spacing": 1.6,
            "text_color": "#FFD8E8",
            "edge_color": "#A83B6C",
            "italic": True,
            "italic_translation": True,
        },
    }
    account_b = {
        "text_color": "#FFFFFF",
        "italic": False,
        "op_style": {
            "position": "top-right",
            "line_spacing": 1.2,
            "text_color": "#D6FFE8",
            "edge_color": "#1E5B4C",
            "italic": False,
            "italic_translation": False,
        },
    }

    ass_a = restyle_ai_ass(canonical_ass, account_a)
    ass_b = restyle_ai_ass(canonical_ass, account_b)
    assert ass_a != ass_b

    # Account A: left-vertical (\an4), vertically stacked characters (\N), OP_CN italic=1, pink text (#FFD8E8 -> &H00E8D8FF)
    assert "\\an4" in ass_a
    assert "最\\N初\\N亦" in ass_a
    assert "Style: OP_CN," in ass_a and "&H00E8D8FF" in ass_a
    op_cn_a = next(line for line in ass_a.splitlines() if line.startswith("Style: OP_CN,"))
    assert op_cn_a.split(",")[8] == "1"

    # Account B: top-right (\an9), horizontal text, OP_CN italic=0, mint text (#D6FFE8 -> &H00E8FFD6)
    assert "\\an9" in ass_b
    assert "最初亦是最后的祈愿" in ass_b
    op_cn_b = next(line for line in ass_b.splitlines() if line.startswith("Style: OP_CN,"))
    assert op_cn_b.split(",")[8] == "0"
    assert "&H00E8FFD6" in op_cn_b

    # WebVTT conversion preserves per-account roles, italic tags, and song positions across adjust_vtt_for_player
    vtt_a = adjust_vtt_for_player(ass_to_vtt(canonical_ass, style_prefs=account_a), line=90, offset_x=0)
    vtt_b = adjust_vtt_for_player(ass_to_vtt(canonical_ass, style_prefs=account_b), line=90, offset_x=0)
    assert "<i><c.ani-op.ani-op-zh>" in vtt_a
    assert "x-role:song" in vtt_a
    assert "align:start" in vtt_a
    assert "<i><c.ani-op.ani-op-zh>" not in vtt_b
    assert "<c.ani-op.ani-op-zh>" in vtt_b
    assert "align:end" in vtt_b
    # Song cue on Account B stays near top (line:2.2% / <= 20%), not dragged down to line:90%
    op_timing_b = next(line for line in vtt_b.splitlines() if "00:00:10.000 --> 00:00:14.000" in line)
    assert "line:90%" not in op_timing_b

    # Legacy ASS without v2 marker must pass through untouched
    legacy_ass = canonical_ass.replace(DYNAMIC_AI_ASS_MARKER + "\n", "")
    assert is_dynamic_ai_ass(legacy_ass) is False
    assert restyle_ai_ass(legacy_ass, account_a) == legacy_ass
