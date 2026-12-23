"""Agent 真实任务实测: 真 LLM + 真 _agentic_research 循环 + 拟真工具数据.

用法: .venv/bin/python tools/eval_agent_e2e.py
经 SSH 从生产读取 AI 设置(密钥不落盘不打印), 本地直连模型 API,
用拟真的 qB/Bangumi/片库数据跑 4 类真实请求, 校验工具决策与回答契约.
每次修改提示词/工具后运行一次作为行为回归.
"""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, "/home/example/Documents/Codex/aniplayer/backend")
sys.path.insert(0, "/home/example/Documents/Codex/aniplayer")


from ab_monitor.capabilities.agent import AgentMetadataCapabilities
from ab_monitor.config import AppConfig
from ab_monitor.integrations.capabilities import LegacyCatalogAdapter
from ab_monitor.integrations.legacy import build_runtime, configured_model, diagnostic_model_trace
from ab_monitor.services.agent import AgentService

CONFIG = replace(AppConfig.from_env(), legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")


def _load_ai_settings() -> dict[str, Any]:
    """从生产读取 AI 设置(仅内存, 不打印密钥), 供本地直连模型 API。"""
    remote_code = (
        "import json,sqlite3;"
        "c=sqlite3.connect('file:/opt/ab-bangumi-monitor/state.db?mode=ro',uri=True);"
        "print(json.dumps(json.loads(c.execute('select value_json from app_settings limit 1')"
        ".fetchone()[0]).get('ai') or {}))"
    )
    proc = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "root@192.0.2.10",
         "/usr/bin/python3.14 -c " + shlex.quote(remote_code)],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode != 0:
        raise SystemExit(f"无法读取生产 AI 设置: {proc.stderr.strip()[:200]}")
    return json.loads(proc.stdout.strip())

AI = _load_ai_settings()

QB_TORRENTS = [
    {"name": "【KNA字幕组】【伪恋: nisekoi:】[第01话][1920x1080][X264 Hi10P MKV][繁体外挂]",
     "state": "pausedDL", "progress": 0.0, "dlspeed": 0,
     "hash": "aa01" * 10, "magnet_uri": "magnet:?xt=urn:btih:" + "aa01" * 10 + "&tr=udp://tracker/announce"},
    {"name": "伪恋第二季【BDRIP1080P】", "state": "pausedDL", "progress": 0.0, "dlspeed": 0,
     "hash": "bb02" * 10, "magnet_uri": ""},
    {"name": "[SubGroup] 葬送的芙莉莲 [01-28][1080p]", "state": "uploading", "progress": 1.0, "dlspeed": 0,
     "hash": "cc03" * 10, "magnet_uri": "magnet:?xt=urn:btih:" + "cc03" * 10},
]

SNAPSHOT = {"items": [
    {"id": 52, "title": "伪恋：", "raw_title": "伪恋：", "season": 1, "status": "missing",
     "save_path": "/downloads/伪恋：/Season 1",
     "bangumi_tv": {"subject": {"id": 114758, "name": "ニセコイ:", "name_cn": "伪恋：", "summary": "第二季。", "air_date": "2015-04-10", "rating": {"score": 7.6}, "images": {}}},
     "episode_statuses": [{"episode": n, "status": "missing", "playable": False, "local_files": 0} for n in range(1, 13)]},
    {"id": 90, "title": "葬送的芙莉莲", "raw_title": "葬送的芙莉莲", "season": 1, "status": "ok",
     "bangumi_tv": {"subject": {"id": 425998, "name": "葬送のフリーレン", "name_cn": "葬送的芙莉莲", "summary": "魔法与旅途。", "air_date": "2023-09-29", "rating": {"score": 9.4}, "images": {}}},
     "episode_statuses": [{"episode": 1, "status": "complete", "playable": True, "local_files": 1}]},
]}

BGM_SEARCH = {"data": [
    {"id": 425998, "name": "葬送のフリーレン", "name_cn": "葬送的芙莉莲", "date": "2023-09-29",
     "rating": {"score": 9.4, "total": 30000}, "images": {}, "summary": "勇者一行后的精灵魔法使旅途。"},
]}


class StubMonitor:
    def status_snapshot(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return SNAPSHOT

    qb = SimpleNamespace(torrents=lambda: QB_TORRENTS)
    bangumi = SimpleNamespace(
        search_subject=lambda term: BGM_SEARCH if "芙莉莲" in term or "フリーレン" in term else {"data": []},
        subject=lambda sid: {"id": 425998, "name": "葬送のフリーレン", "name_cn": "葬送的芙莉莲", "date": "2023-09-29", "rating": {"score": 9.4}, "images": {}, "tags": [{"name": "奇幻", "count": 900}, {"name": "治愈", "count": 500}], "summary": "勇者一行后的精灵魔法使旅途。"},
        related_subjects=lambda sid: [],
        search_subjects_by_tag=lambda *a, **k: {"data": []},
        search_persons=lambda q: {"data": []},
        person_subjects=lambda pid: [],
        calendar=lambda: [],
    )
    mikan_catalog = SimpleNamespace(
        search=lambda term: {"items": []},
        cached_cover_url=lambda remote, fetch_missing=False: remote,
    )

def run_case(name: str, query: str, checks: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        runtime = build_runtime(replace(CONFIG, root_dir=Path(tmp), state_db=Path(tmp) / "state.db",
            upload_dir=Path(tmp) / "uploads", app_releases_dir=Path(tmp) / "app-releases"), compatibility=False)
        try:
            source = StubMonitor()
            runtime.research = replace(runtime.research,
                metadata=AgentMetadataCapabilities(
                    source.bangumi.search_subject, lambda value, refresh: source.bangumi.subject(value),
                    source.bangumi.related_subjects, source.bangumi.calendar, source.bangumi.search_subjects_by_tag,
                    source.bangumi.search_persons, source.bangumi.person_subjects, source.mikan_catalog.search),
                catalog=LegacyCatalogAdapter(lambda refresh, force: SNAPSHOT),
                model=lambda: configured_model(CONFIG, AI), public_proxy=lambda: None)
            def reject_mutation(*args: Any, **kwargs: Any) -> None:
                raise ValueError("eval does not modify real download state")
            runtime.downloads = replace(runtime.downloads,
                qb=replace(runtime.downloads.qb, torrents=lambda: QB_TORRENTS,
                    resume=reject_mutation, top_priority=reject_mutation, add_url=reject_mutation,
                    add_torrent_bytes=reject_mutation, delete=reject_mutation,
                    torrent_files=lambda value: [], set_file_priority=reject_mutation), retry=reject_mutation)
            service = AgentService(runtime)
            print("=" * 66)
            print(f"场景: {name}\n用户: {query}")
            result = service._agentic_research(
                {"search_terms": [], "genres": [], "exclude": [], "min_rating": None,
                 "local_only": False, "exclude_local": False, "conversation_only": False,
                 "needs_clarification": False, "completed": None},
                query, [],
            )
            stats = result.get("retrieval_stats") or {}
            calls = stats.get("tool_calls") or {}
            answer = str(result.get("answer") or "")
            items = result.get("items") or []
            print(f"工具调用: {calls or '无'} | 模型: {diagnostic_model_trace(CONFIG)} | 候选: {len(items)}")
            print("回答:", answer.replace("\n", " ")[:300])
            ok = True
            for label, check in checks.items():
                passed = bool(check(result, calls, answer))
                ok = ok and passed
                print(("  PASS " if passed else "  FAIL ") + label)
            print(("== PASS " if ok else "== FAIL ") + name)
            CASE_RESULTS.append((name, ok))
        finally:
            runtime.close()
            runtime.repository.engine.dispose()


CASE_RESULTS: list[tuple[str, bool]] = []

run_case(
    "寒暄不调工具",
    "你好呀，小寻今天心情怎么样？",
    {"零工具调用": lambda r, c, a: sum(c.values()) == 0,
     "有回答": lambda r, c, a: len(a) >= 4},
)
run_case(
    "查下载进度",
    "检查一下伪恋第二季的下载进度",
    {"调用了 list_active_downloads": lambda r, c, a: c.get("list_active_downloads", 0) >= 1,
     "回答含任务信息": lambda r, c, a: ("暂停" in a or "0" in a or "伪恋" in a) and "没有查到" not in a and "查不到" not in a},
)
run_case(
    "点名找片",
    "我想看葬送的芙莉莲",
    {"调用了 search_bangumi": lambda r, c, a: c.get("search_bangumi", 0) >= 1,
     "候选含正确 subject": lambda r, c, a: any(i.get("bangumi_subject_id") == 425998 for i in r.get("items") or []),
     "标注本地可播": lambda r, c, a: any(i.get("locally_available") for i in r.get("items") or [])},
)
run_case(
    "要当前任务磁力",
    "给我伪恋第二季正在用的磁力链接",
    {"调用了 list_active_downloads": lambda r, c, a: c.get("list_active_downloads", 0) >= 1,
     "回答含 magnet": lambda r, c, a: "magnet:" in a},
)

print("=" * 66)
failed = [name for name, ok in CASE_RESULTS if not ok]
print(f"总计 {len(CASE_RESULTS) - len(failed)}/{len(CASE_RESULTS)} 场景通过" + (f"；失败: {failed}" if failed else ""))
sys.exit(1 if failed else 0)
