"""刮削确认 agent 自动处理调度的回归测试。

背景: 生产 55 个 scrape_review 卡从 2026-08 堆积至今——原设计只有人工
「处理」弹窗, agent 既没有读写工具也没有后台分流。本模块验证:
dispatch_pending 的新项分流/attempted 节流/开关, 以及两个工具的
list/resolve 行为(与设置页「处理」弹窗同一服务端原语)。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.agents.builtin_tools import ListScrapeReviewsTool, ResolveScrapeReviewTool
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.scrape_review_dispatch import ScrapeReviewRun, dispatch_pending, record_scrape_tool_result
from agent_test_support import FakeCache, runtime_with_jobs


def _review_group(item_id: int, title: str, *, season: int = 1, note: str = "") -> dict[str, Any]:
    metadata = {"frame_identify": {"note": note, "auto_applied": False}} if note else {}
    return {
        "item": {"id": item_id, "title": title, "folder_name": title, "season": season,
                 "installment_kind": "tv", "metadata": metadata, "available": True},
        "candidates": [
            {"id": 900 + item_id, "item_id": item_id, "provider": "bangumi", "provider_id": str(1000 + item_id),
             "title": title, "year": "2024", "score": 0.42, "llm_explanation": "标题与文件夹名高度一致", "state": "pending"},
        ],
    }


class FakeLibrary:
    def __init__(self, groups: list[dict[str, Any]]) -> None:
        first = (groups[0] or {}).get("item") or {} if groups else {}
        self.ignored: list[int] = []

        def apply_item_metadata(item_id: int, values: dict[str, Any], *, state: str, confidence: float) -> dict[str, Any]:
            self.ignored.append(item_id)
            return {"item": {"id": item_id}}

        self.repository = SimpleNamespace(list_reviews=lambda: groups, get_item=lambda item_id: dict(first),
                                          apply_item_metadata=apply_item_metadata)
        self.resolved: list[tuple[int, int]] = []
        self.rescraped: list[int] = []
        self.synced = 0

    def resolve_candidate(self, candidate_id: int, *, expected_item_id: int | None = None) -> dict[str, Any]:
        self.resolved.append((candidate_id, expected_item_id or 0))
        return {"item": {"id": expected_item_id, "title": "已采纳"}}

    def scrape_item(self, item_id: int, *, force: bool = False) -> dict[str, Any]:
        self.rescraped.append(item_id)
        return {"item": {"id": item_id}}

    def sync_review_jobs(self) -> None:
        self.synced += 1


def _runtime(groups: list[dict[str, Any]], *, cache: Any | None = None, admin: bool = True) -> SimpleNamespace:
    repository = StateRepository(Path("/tmp") / f"scrape-dispatch-{id(groups)}.db")
    repository.initialize()
    return SimpleNamespace(
        media_library=FakeLibrary(groups),
        cache=cache or FakeCache(),
        repository=repository,
        configuration=SimpleNamespace(private_payload=lambda: {"services": {}}),
        web_auth=SimpleNamespace(list_users=lambda: [{"id": "admin-1", "role": "admin", "enabled": True}] if admin else []),
    )


def _ctx(runtime: Any) -> AgentToolContext:
    return AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()},
                            service=SimpleNamespace(), user_id="admin-1", permissions=frozenset({"media.manage"}), is_admin=True)


def _finish_batch(runtime: Any, job_extra: dict[str, Any]) -> None:
    run = ScrapeReviewRun.from_job_detail(job_extra["scrape_review"])
    context = _ctx(runtime)
    context.scrape_review = run
    tool = ListScrapeReviewsTool(lambda value, limit: str(value or "")[:limit])
    record_scrape_tool_result("list_scrape_reviews", json.dumps(tool.execute({}, context)), context.seen, run)
    assert run is not None
    run.finish(runtime)


def test_dispatch_pending_sends_new_reviews_to_agent() -> None:
    runtime = _runtime([_review_group(38, "幻想万華鏡", note="画面识别无法确定（置信度 40%）"), _review_group(80, "青春猪头少年")])
    runs: list[tuple[dict[str, Any], str, dict[str, Any]]] = []

    def enqueue(owner: dict[str, Any], query: str, **kwargs: Any) -> None:
        runs.append((owner, query, kwargs))

    result = dispatch_pending(runtime, enqueue_agent=enqueue)
    assert result["status"] == "dispatched" and result["dispatched"] == 2
    assert len(runs) == 1
    owner, query, kwargs = runs[0]
    assert owner["role"] == "admin"
    assert "list_scrape_reviews" in query and "resolve_scrape_review" in query
    assert "不要强行确认" in query
    # 系统任务必须走 hidden 会话: 不出现在小寻历史、不占用户次数。
    assert kwargs["hidden"] is True
    assert kwargs["job_title"] == "刮削确认：小寻自动核对 2 项"
    assert "进度只显示在任务列表" in kwargs["job_message"]
    assert kwargs["action_key"].startswith("scrape-review:")
    assert kwargs["job_extra"]["scrape_review"]["item_ids"] == [38, 80]
    _finish_batch(runtime, kwargs["job_extra"])
    # 工具清单实际返回且核对完成后, 第二轮不再触发。
    again = dispatch_pending(runtime, enqueue_agent=enqueue)
    assert again["status"] == "idle" and again["pending"] == 2


def test_dispatch_disabled_and_no_admin_paths() -> None:
    runtime = _runtime([_review_group(38, "幻想万華鏡")])
    runtime.configuration = SimpleNamespace(private_payload=lambda: {"services": {"agent_auto_scrape_review": False}})
    assert dispatch_pending(runtime, enqueue_agent=lambda *_: None)["status"] == "disabled"
    runtime2 = _runtime([_review_group(38, "幻想万華鏡")], admin=False)
    assert dispatch_pending(runtime2, enqueue_agent=lambda *_: None)["status"] == "no_admin"


def test_dispatch_enqueue_failure_does_not_mark_attempted() -> None:
    runtime = _runtime([_review_group(38, "幻想万華鏡")])

    def failing(owner: dict[str, Any], query: str, **kwargs: Any) -> None:
        raise RuntimeError("ai unavailable")

    assert dispatch_pending(runtime, enqueue_agent=failing)["status"] == "enqueue_failed"
    retry = dispatch_pending(runtime, enqueue_agent=lambda *_args, **_kwargs: None)
    assert retry["status"] == "dispatched"


def test_list_scrape_reviews_tool_groups_candidates() -> None:
    runtime = _runtime([_review_group(80, "青春猪头少年不会梦到红书包女孩", season=2, note="画面识别无法确定（置信度 55%），AI 判断：类似猪头少年画风")])
    result = ListScrapeReviewsTool(lambda value, limit=500: str(value or "")[:limit]).execute({}, _ctx(runtime))
    assert result["ok"] is True and result["total"] == 1
    row = result["results"][0]
    assert row["item_id"] == 80 and row["title"].endswith("第2季")
    assert "置信度 55%" in row["frame_identify_note"]
    assert row["candidates"][0]["candidate_id"] == 980 and row["candidates"][0]["provider"] == "bangumi"


def test_resolve_scrape_review_tool_actions() -> None:
    runtime = _runtime([_review_group(80, "青春猪头少年不会梦到红书包女孩")])
    library = runtime.media_library

    accepted = ResolveScrapeReviewTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"item_id": 80, "action": "accept", "candidate_id": 980}, _ctx(runtime))
    assert accepted["ok"] is True and library.resolved == [(980, 80)]
    assert library.synced == 1

    ignored = ResolveScrapeReviewTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"item_id": 80, "action": "ignore"}, _ctx(runtime))
    assert ignored["ok"] is True and library.ignored == [80]

    rescraped = ResolveScrapeReviewTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"item_id": 80, "action": "rescrape"}, _ctx(runtime))
    assert rescraped["ok"] is True and library.rescraped == [80]

    missing_candidate = ResolveScrapeReviewTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"item_id": 80, "action": "accept"}, _ctx(runtime))
    assert missing_candidate["ok"] is False and "candidate_id" in missing_candidate["error"]

    library.repository.list_reviews = lambda: []
    library.resolve_candidate = lambda candidate_id, expected_item_id=None: (_ for _ in ()).throw(KeyError(candidate_id))
    consumed = ResolveScrapeReviewTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"item_id": 80, "action": "accept", "candidate_id": 1}, _ctx(runtime))
    assert consumed["ok"] is False and "不存在" in consumed["error"]

    library.resolve_candidate = lambda candidate_id, expected_item_id=None: (_ for _ in ()).throw(ValueError("候选不属于当前媒体条目"))
    foreign = ResolveScrapeReviewTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"item_id": 81, "action": "accept", "candidate_id": 1}, _ctx(runtime))
    assert foreign["ok"] is False and "不属于" in foreign["error"]


def test_resolve_tool_without_media_library() -> None:
    runtime = runtime_with_jobs(monitor=SimpleNamespace(), repository=object(), legacy=SimpleNamespace())
    runtime.media_library = None
    result = ResolveScrapeReviewTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"item_id": 1, "action": "ignore"}, _ctx(runtime))
    assert result["ok"] is False and "媒体库服务不可用" in result["error"]


def _unmatched_group(item_id: int, title: str) -> dict[str, Any]:
    return {
        "item": {"id": item_id, "title": title, "folder_name": title, "season": 1,
                 "installment_kind": "movie", "metadata": {}, "available": True,
                 "scrape_state": "unmatched", "updated_at": 1.0},
        "candidates": [],
    }


def test_dispatch_pending_covers_unmatched_items_without_candidates() -> None:
    """0 候选的 unmatched 条目(「剧场版」类空词死路)也要进 AI 核对面。"""
    runtime = _runtime([_unmatched_group(291, "剧场版")])
    runs: list[tuple[dict[str, Any], str, dict[str, Any]]] = []

    def enqueue(owner: dict[str, Any], query: str, **kwargs: Any) -> None:
        runs.append((owner, query, kwargs))

    result = dispatch_pending(runtime, enqueue_agent=enqueue)
    assert result["status"] == "dispatched" and result["dispatched"] == 1
    assert runs and "没有候选" in runs[0][1] and "provider/provider_id" in runs[0][1]
    assert runs[0][2]["job_extra"]["scrape_review"]["item_ids"] == [291]
    _finish_batch(runtime, runs[0][2]["job_extra"])
    again = dispatch_pending(runtime, enqueue_agent=enqueue)
    assert again["status"] == "idle"


def test_resolve_tool_binds_provider_id_for_candidateless_item() -> None:
    runtime = _runtime([_unmatched_group(291, "剧场版")])
    library = runtime.media_library
    bound: list[tuple[int, str, str]] = []

    def resolve_provider_id(item_id: int, provider: str, provider_id: str, *, expected_review_revision: float) -> dict[str, Any]:
        assert expected_review_revision == 1.0
        bound.append((item_id, provider, provider_id))
        return {"item": {"id": item_id, "title": "天降之物 计时的悲伤女神"}}

    library.resolve_provider_id = resolve_provider_id
    tool = ResolveScrapeReviewTool(lambda value, limit=500: str(value or "")[:limit])
    context = _ctx(runtime)
    context.seen["bangumi_search"] = {12576, 999999999}
    result = tool.execute(
        {"item_id": 291, "action": "accept", "provider": "Bangumi", "provider_id": "12576"}, context)
    assert result["ok"] is True and result["message"] == "已按来源 ID 绑定元数据。"
    assert bound == [(291, "bangumi", "12576")]
    assert library.synced == 1

    # candidate_id 优先: 两者都给时按候选采纳, 不走绑定。
    library.resolve_candidate = lambda candidate_id, expected_item_id=None: {"item": {"id": expected_item_id}}
    both = tool.execute(
        {"item_id": 291, "action": "accept", "candidate_id": 5, "provider": "bangumi", "provider_id": "1"},
        _ctx(runtime))
    assert both["ok"] is True and both["message"] == "已采纳该候选元数据。"
    assert bound == [(291, "bangumi", "12576")]

    # 两者都不给: 明确报错而非静默。
    missing = tool.execute({"item_id": 291, "action": "accept"}, _ctx(runtime))
    assert missing["ok"] is False and "provider+provider_id" in missing["error"]

    # 绑定到不存在的条目: 服务端 ValueError 原文透传。
    library.resolve_provider_id = lambda item_id, provider, provider_id, **kwargs: (_ for _ in ()).throw(ValueError("Bangumi 条目不存在"))
    missing_subject = tool.execute(
        {"item_id": 291, "action": "accept", "provider": "bangumi", "provider_id": "999999999"}, context)
    assert missing_subject["ok"] is False and "Bangumi 条目不存在" in missing_subject["error"]


def test_list_reviews_includes_unmatched_items_without_candidates(tmp_path: Path) -> None:
    """仓储层: unmatched 无候选条目必须出现在确认列表(candidates 为空),
    matched/review-with-candidates 行为不变。"""
    from ab_monitor.repositories.media import MediaRepository

    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    repository = MediaRepository(state)
    repository.create_root({
        "name": "本地媒体", "path": "/media/library", "host_path": "/media/library",
        "enabled": True, "metadata_language": "zh-CN", "source_priority": ["bangumi", "tmdb"],
        "scan_interval_seconds": 0,
    })
    repository.upsert_item(1, "天降之物/剧场版", {
        "folder_name": "剧场版", "title": "剧场版", "normalized_title": "剧场版",
        "season": 1, "installment_kind": "movie", "scrape_state": "unmatched", "metadata": {},
    })
    repository.upsert_item(1, "有候选作品", {
        "folder_name": "有候选作品", "title": "有候选作品", "normalized_title": "有候选作品",
        "season": 1, "installment_kind": "tv", "scrape_state": "review", "metadata": {},
    })
    repository.upsert_item(1, "已匹配作品", {
        "folder_name": "已匹配作品", "title": "已匹配作品", "normalized_title": "已匹配作品",
        "season": 1, "installment_kind": "tv", "scrape_state": "matched", "metadata": {},
    })
    items = {row["title"]: int(row["id"]) for row in repository.list_items(available_only=False)}
    repository.replace_candidates(items["有候选作品"], [{
        "provider": "bangumi", "provider_id": "2617", "title": "天降之物",
        "year": 2009, "score": 0.5, "payload": {"id": 2617},
    }])
    groups = {int(group["item"]["id"]): group for group in repository.list_reviews()}
    assert groups[items["剧场版"]]["candidates"] == []
    assert len(groups[items["有候选作品"]]["candidates"]) == 1
    assert items["已匹配作品"] not in groups
    # 确认面上下文: 「剧场版」条目标题无信息量 → 系列层可读标题 + 完整落盘路径。
    movie_group = groups[items["剧场版"]]
    assert movie_group["display_title"] == "天降之物 剧场版"
    assert movie_group["media_path"] == "/media/library/天降之物/剧场版"


def test_provider_binding_refuses_items_not_awaiting_confirmation() -> None:
    """独立验收 P1(2026-11-07) 回归: 模型驱动的按来源 ID 绑定只允许作用于
    待确认清单内的条目——matched/ignored 条目与不在清单里的条目一律拒绝,
    防止幻觉/注入的来源 ID 以 confidence 1.0 覆盖既有元数据。"""
    runtime = _runtime([_unmatched_group(291, "剧场版")])
    library = runtime.media_library
    bound: list[tuple[int, str, str]] = []

    def resolve_provider_id(item_id: int, provider: str, provider_id: str, *, expected_review_revision: float) -> dict[str, Any]:
        bound.append((item_id, provider, provider_id))
        return {"item": {"id": item_id, "title": "已绑定"}}

    library.resolve_provider_id = resolve_provider_id
    tool = ResolveScrapeReviewTool(lambda value, limit=500: str(value or "")[:limit])

    context = _ctx(runtime)
    context.seen["bangumi_search"] = {777, 12576}

    # matched 条目: 即便id在清单参数里给到也必须拒绝。
    library.repository.get_item = lambda item_id: {"id": item_id, "scrape_state": "matched", "title": "已匹配"}
    matched = tool.execute(
        {"item_id": 291, "action": "accept", "provider": "bangumi", "provider_id": "777"}, context)
    assert matched["ok"] is False and "不在待确认状态" in matched["error"]
    assert bound == []

    # 待确认状态但已不在确认清单(候选被消费/离线): 拒绝。
    library.repository.get_item = lambda item_id: {"id": item_id, "scrape_state": "unmatched", "title": "x"}
    library.repository.list_reviews = lambda: []
    gone = tool.execute(
        {"item_id": 291, "action": "accept", "provider": "bangumi", "provider_id": "777"}, context)
    assert gone["ok"] is False and "确认清单" in gone["error"]
    assert bound == []

    # 条目不存在: 拒绝。
    library.repository.get_item = lambda item_id: None
    missing = tool.execute(
        {"item_id": 291, "action": "accept", "provider": "bangumi", "provider_id": "777"}, context)
    assert missing["ok"] is False and "不在待确认状态" in missing["error"]

    # 清单内的 unmatched 条目: 正常绑定(既有契约不回退)。
    library.repository.get_item = lambda item_id: {"id": item_id, "scrape_state": "unmatched", "title": "剧场版", "updated_at": 1.0}
    library.repository.list_reviews = lambda: [_unmatched_group(291, "剧场版")]
    ok = tool.execute(
        {"item_id": 291, "action": "accept", "provider": "bangumi", "provider_id": "12576"}, context)
    assert ok["ok"] is True and ok["message"] == "已按来源 ID 绑定元数据。"
    assert bound == [(291, "bangumi", "12576")]


def test_dispatch_moves_to_next_batch_after_presented_items_finish() -> None:
    groups = [_review_group(index, f"待确认 {index}") for index in range(1, 32)]
    runtime = _runtime(groups)
    enqueued: list[dict[str, Any]] = []
    first = dispatch_pending(runtime, enqueue_agent=lambda *a, **kw: enqueued.append(kw))
    assert first["status"] == "dispatched" and first["dispatched"] == 8
    first_batch = enqueued[0]["job_extra"]
    assert first_batch["scrape_review"]["item_ids"] == list(range(1, 9))
    _finish_batch(runtime, first_batch)
    second = dispatch_pending(runtime, enqueue_agent=lambda *a, **kw: enqueued.append(kw))
    assert second["status"] == "dispatched" and second["dispatched"] == 8
    assert enqueued[1]["job_extra"]["scrape_review"]["item_ids"] == list(range(9, 17))


def test_list_tool_prioritizes_unattempted_items_in_window() -> None:
    """清单窗口把未被尝试的项排前(验收 P2): 积压超窗时, 新进入的项不会被
    已尝试的旧项挤出小寻可见清单。"""
    prior = [_review_group(index, f"既有待确认 {index}") for index in range(1, 31)]
    unseen = _unmatched_group(31, "新剧场版")
    runtime = _runtime([*prior, unseen])
    for group in prior:
        runtime.cache.set("scrape_review_agent", f"attempted:{group['item']['id']}", {"at": 1})
    result = ListScrapeReviewsTool(lambda value, limit=500: str(value or "")[:limit]).execute({}, _ctx(runtime))
    assert result["ok"] is True and result["total"] == 31
    assert len(result["results"]) == 30
    assert result["results"][0]["item_id"] == 31
    assert all(row["item_id"] != 1 for row in result["results"][:1])


def test_worker_does_not_queue_reviews_until_model_is_available(tmp_path: Path) -> None:
    from ab_monitor.worker import Worker

    library = FakeLibrary([_review_group(11, "Private collection"), _review_group(12, "Other collection")])
    enabled = False
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    calls = []
    worker = Worker.__new__(Worker)
    worker.owner = "selfhost-test"
    worker.runtime = SimpleNamespace(
        media_library=library,
        cache=FakeCache(),
        repository=repository,
        research=SimpleNamespace(model=lambda: SimpleNamespace(available=lambda: enabled)),
        configuration=SimpleNamespace(private_payload=lambda: {"services": {}}),
        web_auth=SimpleNamespace(list_users=lambda: [{"id": "local", "role": "admin"}]),
    )
    worker.agent = SimpleNamespace(enqueue=lambda *_args, **kwargs: calls.append(kwargs))
    try:
        worker.last_scrape_review_dispatch = 0
        worker.schedule_scrape_review_dispatch()
        assert calls == []
        enabled = True
        worker.last_scrape_review_dispatch = 0
        worker.schedule_scrape_review_dispatch()
        assert len(calls) == 1
    finally:
        repository.engine.dispose()
