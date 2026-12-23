"""跨季度字幕记忆、每集精炼总结、专有词汇表持久化与双语 ASR 上下文纠错测试。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.aisubs import service as service_module
from ab_monitor.aisubs.series_memory import (
    MAX_SUMMARY_CHARS,
    SeriesMemoryStore,
    merge_glossaries,
    resolve_series_ref,
    select_prior_summaries,
    summarize_episode_and_glossary,
)
from ab_monitor.aisubs.translation import build_glossary, translate_batch

from tests.test_ai_subtitle_domain import ACTOR, _make_pipeline, _RecordingOpener


def test_resolve_series_ref_unifies_seasons_and_movies() -> None:
    s1 = resolve_series_ref(
        {"item": {"title": "葬送的芙莉莲", "season": 1}},
        bangumi_id=101,
        episode=1,
    )
    s2_cn = resolve_series_ref(
        {"item": {"title": "葬送的芙莉莲 第二季", "season": 2}},
        bangumi_id=202,
        episode=1,
    )
    s2_roman = resolve_series_ref(
        {"item": {"title": "葬送的芙莉莲 Ⅱ"}},
        bangumi_id=203,
        episode=2,
    )
    movie = resolve_series_ref(
        {"item": {"title": "剧场版 葬送的芙莉莲"}},
        bangumi_id=301,
        episode=1,
    )
    assert s1.series_key == s2_cn.series_key == s2_roman.series_key == movie.series_key
    assert s1.season == 1
    assert s2_cn.season == 2
    assert s2_roman.season == 2
    assert s1.order_tuple < s2_cn.order_tuple < s2_roman.order_tuple


def test_merge_glossaries_locks_established_names_and_enriches_notes() -> None:
    base = {
        "names": [{"ja": "フリーレン", "zh": "芙莉莲", "hits": 2}],
        "terms": [{"ja": "ゾルトラーク", "zh": "一般攻击魔法"}],
        "style": "克制温柔的奇幻旅行语调。",
    }
    incoming = {
        "names": [
            {"ja": "フリーレン", "zh": "弗里伦", "note": "精灵大魔法使"},
            {"ja": "フェルン", "zh": "菲伦", "note": "芙莉莲的徒弟"},
        ],
        "terms": [{"ja": "ミミック", "zh": "宝箱怪"}],
        "style": "菲伦对芙莉莲用敬语。",
    }
    merged = merge_glossaries(base, incoming, prefer_existing_translation=True, increment_hits=True)
    by_ja = {row["ja"]: row for row in merged["names"]}
    # 锁定已有译名「芙莉莲」, 不被漂移译法覆盖, 但吸收了更丰富的 note 并累加 hits。
    assert by_ja["フリーレン"]["zh"] == "芙莉莲"
    assert by_ja["フリーレン"]["note"] == "精灵大魔法使"
    assert by_ja["フリーレン"]["hits"] == 3
    assert by_ja["フェルン"]["zh"] == "菲伦"
    assert len(merged["terms"]) == 2
    assert "克制温柔" in merged["style"] and "敬语" in merged["style"]


def test_select_prior_summaries_is_chronological_and_spoiler_free() -> None:
    cache: dict[tuple[str, str], Any] = {}
    store = SeriesMemoryStore(lambda ns, k: cache.get((ns, k)), lambda ns, k, v: cache.__setitem__((ns, k), v))
    s1_e1 = resolve_series_ref({"item": {"title": "葬送的芙莉莲", "season": 1}}, bangumi_id=101, episode=1)
    s1_e2 = resolve_series_ref({"item": {"title": "葬送的芙莉莲", "season": 1}}, bangumi_id=101, episode=2)
    s1_e10 = resolve_series_ref({"item": {"title": "葬送的芙莉莲", "season": 1}}, bangumi_id=101, episode=10)
    s2_e1 = resolve_series_ref({"item": {"title": "葬送的芙莉莲 第二季", "season": 2}}, bangumi_id=202, episode=1)

    store.save_episode(s1_e1, summary="第一集：勇者一行凯旋与辛美尔离世。")
    store.save_episode(s1_e10, summary="第十集：击败断头台阿乌拉。")
    store.save_episode(s1_e2, summary="第二集：收留菲伦并开始修行。")

    memory = store.load(s1_e1.series_key)
    # 重翻第 2 集时只能看到第 1 集, 不能剧透第 10 集。
    prior_for_e2 = select_prior_summaries(memory, s1_e2)
    assert len(prior_for_e2) == 1
    assert "第一集" in prior_for_e2[0]["summary"]

    # 第 2 季第 1 集可以跨季读到第 1 季的全部前情(按集数正序)。
    prior_for_s2 = select_prior_summaries(memory, s2_e1)
    assert [row["summary"][:3] for row in prior_for_s2] == ["第一集", "第二集", "第十集"]


def test_translate_batch_accepts_valid_asr_correction_and_rejects_chinese_in_src() -> None:
    captured_prompts: list[dict[str, Any]] = []

    class _CorrectionModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            captured_prompts.append({"system": messages[0]["content"], "user": json.loads(messages[-1]["content"])})
            return {
                "lines": [
                    {
                        "id": "s0001",
                        "src": "フリーレン様、出発の時間です。",
                        "zh": "芙莉莲大人，该出发了。",
                    },
                    {
                        "id": "s0002",
                        # 模拟模型误把中文填进 src -> 守卫必须拒收该 src, 但保留中文译文。
                        "src": "已经到了吗？",
                        "zh": "已经到了吗？",
                    },
                    {
                        "id": "s0003",
                        # 正常无误的行不返回 src。
                        "zh": "走吧。",
                    },
                ]
            }

    cues = [
        {"id": "s0001", "text": "不利レン様、出発の時間です。"},
        {"id": "s0002", "text": "もう着いたの？"},
        {"id": "s0003", "text": "行こう。"},
    ]
    outcome = translate_batch(
        _CorrectionModel(),
        cues,
        title="葬送的芙莉莲 第二季",
        glossary={"names": [{"ja": "フリーレン", "zh": "芙莉莲"}], "terms": [], "style": ""},
        prior_summaries=[{"episode": "第 1 季 第 1 集", "summary": "芙莉莲与菲伦踏上北上之旅。"}],
        sleep=lambda _s: None,
    )
    assert outcome.failures == []
    assert outcome.lines["s0001"] == "芙莉莲大人，该出发了。"
    assert outcome.corrections == {"s0001": "フリーレン様、出発の時間です。"}
    assert "s0002" not in outcome.corrections
    assert "前情提要" in captured_prompts[0]["user"]
    assert "ASR 听写纠错" in captured_prompts[0]["system"]


def test_summarize_episode_clips_overlong_summary_and_degrades_safely() -> None:
    ref = resolve_series_ref({"item": {"title": "测试番", "season": 1}}, bangumi_id=1, episode=1)
    cues = [{"id": "s0001", "text": "おはよう"}, {"id": "s0002", "text": "出発しよう"}]
    translations = {"s0001": "早安", "s0002": "出发吧"}

    class _VerboseModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            return {
                "summary": "这是第一句重要剧情总结。" * 30,
                "names": [{"ja": "リムル", "zh": "利姆尔", "note": "主角"}],
                "terms": [],
                "style": "轻松",
            }

    out = summarize_episode_and_glossary(_VerboseModel(), cues, translations, ref=ref)
    assert out["summary"]
    assert len(out["summary"]) <= MAX_SUMMARY_CHARS
    assert out["glossary"]["names"][0]["zh"] == "利姆尔"

    class _FailingModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            raise RuntimeError("boom")

    degraded = summarize_episode_and_glossary(
        _FailingModel(), cues, translations, ref=ref,
        glossary={"names": [{"ja": "リムル", "zh": "利姆尔"}], "terms": [], "style": ""},
    )
    assert degraded["summary"] == ""
    assert degraded["glossary"]["names"][0]["zh"] == "利姆尔"


def test_build_glossary_inherits_prior_glossary_even_when_model_fails() -> None:
    class _FailingModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            raise ValueError("empty")

    prior = {"names": [{"ja": "フリーレン", "zh": "芙莉莲"}], "terms": [], "style": "克制"}
    result = build_glossary(
        _FailingModel(),
        [{"id": "s0001", "text": "フリーレン"}],
        "葬送的芙莉莲 第二季",
        sleep=lambda _s: None,
        prior_glossary=prior,
    )
    assert result["names"][0]["zh"] == "芙莉莲"


def test_cross_season_pipeline_reads_prior_memory_corrects_both_tracks_and_saves_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端验证: 第 1 季产出总结与词汇表 -> 第 2 季自动读取并纠错日文+中文字幕。"""
    s2_translate_requests: list[dict[str, Any]] = []
    s2_glossary_prompts: list[str] = []

    class _CrossSeasonModel:
        available = True

        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            user = messages[-1]["content"]
            # 1) 完成后总结调用
            if "本集剧本" in user:
                if "第 2 季" in user or "第二季" in user:
                    return {
                        "summary": "第2季第1集：芙莉莲一行抵达北部高原，面对新魔族的伏击。",
                        "names": [{"ja": "シュタルク", "zh": "休塔尔克", "note": "战士"}],
                        "terms": [{"ja": "北部高原", "zh": "北部高原"}],
                        "style": "延续第一季克制沉稳的冒险基调。",
                    }
                return {
                    "summary": "第1季第1集：辛美尔离世后，芙莉莲决心了解人类并踏上新的旅程。",
                    "names": [{"ja": "フリーレン", "zh": "芙莉莲", "note": "精灵魔法使"}],
                    "terms": [{"ja": "ゾルトラーク", "zh": "一般攻击魔法"}],
                    "style": "温柔克制。",
                }
            # 2) 翻译前术语表分析调用
            if "台词清单" in user:
                if "第二季" in user:
                    s2_glossary_prompts.append(user)
                    return {
                        "names": [{"ja": "シュタルク", "zh": "休塔尔克"}],
                        "terms": [],
                        "style": "",
                    }
                return {
                    "names": [{"ja": "フリーレン", "zh": "芙莉莲"}],
                    "terms": [{"ja": "ゾルトラーク", "zh": "一般攻击魔法"}],
                    "style": "温柔克制。",
                }
            # 3) 分批翻译调用
            payload = json.loads(user)
            if "第二季" in str(payload.get("title") or ""):
                s2_translate_requests.append(payload)
            out_lines: list[dict[str, Any]] = []
            for row in payload["lines"]:
                text = str(row["text"])
                if "不利レン" in text:
                    out_lines.append({
                        "id": row["id"],
                        "src": "フリーレン、ゾルトラークだ！",
                        "zh": "芙莉莲，是一般攻击魔法！",
                    })
                else:
                    out_lines.append({"id": row["id"], "zh": f"中译：{text}"})
            return {"lines": out_lines}

    s1_words = [(1.0, 2.5, "フリーレン"), (2.6, 3.8, "旅に出よう。")]
    s2_words = [(1.0, 2.5, "不利レン、"), (2.6, 4.0, "ゾルトラークだ！")]

    class _DualSeasonOpener:
        def __init__(self) -> None:
            self.mode = "s1"

        def open(self, req: Any, timeout: float = 120.0) -> Any:
            words = s1_words if self.mode == "s1" else s2_words
            return _RecordingOpener(words).open(req, timeout=timeout)

    opener = _DualSeasonOpener()
    model = _CrossSeasonModel()
    service, jobs_service, guard, _op, _m, media_video = _make_pipeline(
        tmp_path, opener=opener, model=model, sleep=lambda _s: None,
    )
    s1_video = media_video.parent / "frieren_s1_e1.mkv"
    s2_video = media_video.parent / "frieren_s2_e1.mkv"
    s1_video.write_bytes(b"video-s1")
    s2_video.write_bytes(b"video-s2")
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)

    # 让 playback_sources 支持第 1 季(bangumi_id=101)与第 2 季(bangumi_id=202)
    def _multi_video_payload(bangumi_id: int, episode: float, file_index: int = 0, episode_kind: str = "tv") -> dict[str, Any]:
        if int(bangumi_id) == 202:
            return {
                "item": {"id": 202, "title": "葬送的芙莉莲 第二季", "season": 2},
                "episode": float(episode),
                "file": {"path": str(s2_video), "name": s2_video.name, "duration": 60.0},
            }
        return {
            "item": {"id": 101, "title": "葬送的芙莉莲", "season": 1},
            "episode": float(episode),
            "file": {"path": str(s1_video), "name": s1_video.name, "duration": 60.0},
        }

    service._runtime.playback_sources.video_payload = _multi_video_payload  # type: ignore[method-assign]
    service._runtime.playback_sources.ensure_media_file_path = lambda p: Path(p)  # type: ignore[method-assign]

    # ---- Step 1: 运行第 1 季第 1 集 ----
    opener.mode = "s1"
    s1_sub = service.submit_payload(ACTOR, {"bangumi_id": 101, "episode": 1, "file": 0})
    service.run_job(s1_sub["job"]["id"])
    s1_job = jobs_service.get(s1_sub["job"]["id"])
    assert s1_job is not None and s1_job["status"] == "succeeded", s1_job.get("error")
    assert "辛美尔离世" in str(s1_job["result"].get("summary") or "")
    assert "辛美尔离世" in str(s1_job["aisubs"].get("episode_summary") or "")
    assert any(step["title"] == "本集总结" for step in s1_job["result"]["steps"])

    # ---- Step 2: 运行第 2 季第 1 集(跨季!) ----
    opener.mode = "s2"
    s2_sub = service.submit_payload(ACTOR, {"bangumi_id": 202, "episode": 1, "file": 0})
    service.run_job(s2_sub["job"]["id"])
    s2_job = jobs_service.get(s2_sub["job"]["id"])
    assert s2_job is not None and s2_job["status"] == "succeeded", s2_job.get("error")

    # 1) 验证第 2 季翻译前成功读取了第 1 季的专有词汇表与剧情总结!
    assert s2_glossary_prompts and "芙莉莲" in s2_glossary_prompts[0]
    assert "辛美尔离世" in s2_glossary_prompts[0]
    assert s2_translate_requests
    s2_req = s2_translate_requests[0]
    assert any(row["zh"] == "芙莉莲" for row in s2_req["glossary"]["names"])
    assert any(row["zh"] == "一般攻击魔法" for row in s2_req["glossary"]["terms"])
    assert s2_req.get("前情提要") and "辛美尔离世" in s2_req["前情提要"][0]["summary"]

    # 2) 验证唯一生成的 ASS 同时修正了原始语言字幕(日文)和中文字幕, 且不再额外生成 SRT!
    ass_path = s2_video.with_name(f"[aniplayer生成]{s2_video.stem}.chs&jpn.ass")
    srt_path = s2_video.with_name(f"[aniplayer生成]{s2_video.stem}.chs&jpn.srt")
    assert ass_path.exists()
    assert not srt_path.exists()
    ass_content = ass_path.read_text(encoding="utf-8")
    assert "フリーレン、ゾルトラークだ！" in ass_content
    assert "芙莉莲，是一般攻击魔法！" in ass_content
    assert "不利レン" not in ass_content
    assert s2_job["result"]["asr_corrections"] == 1
    assert s2_job["aisubs"]["asr_corrections"] == 1

    # 3) 验证第 2 季完成后, 跨季记忆已同时保留两季总结与合并后的词汇表!
    status = service.status_payload(ACTOR, 202, 1, 0)
    sm = status["series_memory"]
    assert "北部高原" in sm["episode_summary"]
    assert sm["glossary_names"] >= 2
    assert sm["glossary_terms"] >= 2
    assert sm["prior_episodes"] == 1
