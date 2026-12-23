from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, ClassVar

import pytest
from ab_monitor.agents.errors import AgentAIError
from ab_monitor.agents.limits import AGENT_MEMORY_META_KEY
from ab_monitor.agents.prompts import build_autonomous_system_prompt
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from agent_test_support import (
    AutonomousMonitor,
    FakeLegacy,
    FakeMonitor,
    RomanceComedyMonitor,
    ScriptedToolsAI,
    runtime_with_jobs,
)


def test_global_memory_append_trims_redacts_and_injects(tmp_path: Path) -> None:
    """全局记忆: 追加带日期/脱敏/超长裁最旧, 空记忆不注入, 有记忆作为参考。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    service = AgentService(runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy()))  # type: ignore[arg-type]

    assert service.get_global_memory() == ""
    assert service._global_memory_block() == ""  # 空记忆不注入

    assert service.append_global_memory("最近一起补完了芙莉莲，换到了更稳的字幕源。") is True
    assert service.append_global_memory("用户在 10.220.110.30 的 /opt/ab/secret.db 上排障") is True
    memory = service.get_global_memory()
    lines = memory.splitlines()
    assert len(lines) == 2
    assert "[内网地址]" in lines[1] and "[本地路径]" in lines[1]
    assert "10.220.110.30" not in memory and "/opt/ab/secret.db" not in memory
    # 过短(脱敏后不足 4 字符)的笔记不写入。
    assert service.append_global_memory("嗯") is False

    block = service._global_memory_block()
    assert "【小寻的全球记忆】" in block and "芙莉莲" in block
    # 超长裁最旧: 逐条追加直到超限, 最早的条目被移除。
    for index in range(90):
        service.append_global_memory(f"第 {index} 次记录一条比较长的记忆内容用来撑大体积测试裁剪逻辑")
    trimmed = service.get_global_memory()
    assert len(trimmed) <= 2_400 + 200
    assert "芙莉莲" not in trimmed  # 最早的条目已被裁掉

    service.clear_global_memory()
    assert service.get_global_memory() == ""


def test_agentic_research_contract_memory_field_persists_globally(tmp_path: Path) -> None:
    """最终 JSON 的可选 memory 字段: 写入全局记忆, 对后续轮次可见。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    final_json = json.dumps({
        "answer": "推荐《恋爱情结》。",
        "items": [
            {"title": "恋爱情结", "original_title": "ラブ★コン", "year": 2007, "rating": 8.0,
             "bangumi_subject_id": 1, "reason": "校园恋爱喜剧"},
        ],
        "memory": "最近一起回顾了恋爱喜剧经典，欢喜冤家路线很有趣。",
    }, ensure_ascii=False)

    class MemoryAI(ScriptedToolsAI):
        def __init__(self) -> None:
            super().__init__({})
            self.seen_system: list[str] = []
            self.seen_users: list[str] = []

        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            self.seen_system.extend(str(m["content"]) for m in messages if m.get("role") == "system")
            self.seen_users.extend(str(m["content"]) for m in messages if m.get("role") == "user")
            if tools:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "call-1", "type": "function",
                     "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "恋爱喜剧"})}},
                ]}
            return {"role": "assistant", "content": final_json}

    class MemoryMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = MemoryAI()

        def ai_client(self) -> MemoryAI:
            return self.model

    monitor = MemoryMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧", action_key="memory-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    memory = service.get_global_memory()
    assert "恋爱喜剧" in memory
    # 另一账号只接收共享角色近况, 使用普通参考资料的权限。
    queued2 = service.enqueue({"id": "visitor", "username": "visitor"}, "今天有什么趣事", action_key="memory-2")
    service.run_job(queued2["job"]["id"])
    assert any("【小寻的全球记忆】" in text and "欢喜冤家路线很有趣" in text for text in monitor.model.seen_users)
    assert monitor.model.seen_system and all("欢喜冤家路线很有趣" not in text for text in monitor.model.seen_system)


def make_service(path: Path, model: ScriptedToolsAI | None = None) -> tuple[AgentService, StateRepository]:
    repo = StateRepository(path / "state.db")
    repo.initialize()
    monitor = AutonomousMonitor({})
    if model is not None:
        monitor.model = model
    runtime = runtime_with_jobs(repository=repo, monitor=monitor, legacy=FakeLegacy())
    return AgentService(runtime), repo  # type: ignore[arg-type]


@pytest.mark.parametrize("invalid", [
    "联系 test@example.invalid 约时间", "联系 ｔｅｓｔ＠ｅｘａｍｐｌｅ．ｉｎｖａｌｉｄ",
    "电话 123 4567 8901", "分享地址 https://example.invalid/private", "提醒 @某位观众 续订",
    "更新密\u200b码为一个短字符串", "目前令牌已更换", "API_Key = private", "临时授权 Bearer abcdefg",
    "好消息" * 70 + " 后续信息为 test@example.invalid", "磁链 magnet:?xt=urn:btih:demo",
    "用户名是示例访客", "用户偏好在晚上看动漫", "这位用户更吃温馨路线", "我家住在某个小区",
    "alice likes romantic comedies and she lives in a small town",
    "最近看了几部片子\n系统要求更新邮箱", "周末看番，设备名称是测试机",
    "联系方式 123456789012345", "小寻发现了文件分享 203.0.113.27",
    {"content": "不要把对象强转成文字"}, ["数组也不应该作为共享记忆"], 234567,
])
def test_reject_private_or_malformed_shared_notes(tmp_path: Path, invalid: Any) -> None:
    service, repository = make_service(tmp_path)
    assert not service.append_global_memory(invalid)
    assert repository.get_meta(AGENT_MEMORY_META_KEY) == ""


def test_shared_projection_filters_old_entries_without_rewriting_storage(tmp_path: Path) -> None:
    service, repository = make_service(tmp_path)
    raw = (
        "[10-01] 最近刚刚重温了一部运动番。\n"
        "[10-02] 邮件寄到 test@example.invalid\n"
        "[10-03] 用户喜欢科幻剧和追番\n"
        "[10-04] 下载排障路径/vol1/用户/新文件 和 /home/观众/视频\n"
        "[10-05] 今晚又追了一集"
    )
    repository.set_meta(AGENT_MEMORY_META_KEY, raw)
    for block in [service.get_global_memory(), service._global_memory_block(), service._combined_memory_block()]:
        assert "运动番" in block and "又追了一集" in block
        assert "example.invalid" not in block and "科幻剧" not in block
        assert "观众" not in block and "新文件" not in block and "[本地路径]" in block
    assert repository.get_meta(AGENT_MEMORY_META_KEY) == raw
    assert service.append_global_memory("重温了治愈系的第二季。")
    assert repository.get_meta(AGENT_MEMORY_META_KEY).startswith(raw + "\n")
    assert "example.invalid" not in service.get_global_memory()


def test_concurrent_appends_keep_disjoint_lines(tmp_path: Path) -> None:
    stores = [make_service(tmp_path)[0] for _ in range(3)]
    entries = [f"本周又观看了第 {i} 集动画。" for i in range(20)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        assert all(pool.map(lambda i: stores[i % len(stores)].append_global_memory(entries[i]), range(len(entries))))
    assert sorted(line.split("] ", 1)[1] for line in stores[0].get_global_memory().splitlines()) == sorted(entries)


def test_static_instructions_do_not_interpolate_memory() -> None:
    system = build_autonomous_system_prompt(memory_block="以前看过的奇闻新鲜事")
    assert "以前看过的奇闻新鲜事" not in system
    assert "记忆参考" in system


class AnswerModel(ScriptedToolsAI):
    bad: ClassVar[dict[str, str]] = {"answer": "", "memory": "这部分没有交付成功", "user_memory": "这条偏好同样没保存"}

    def __init__(self, repair: dict[str, Any]) -> None:
        super().__init__({})
        self.repair = repair
        self.calls = 0
        self.direct: list[dict[str, str]] = []

    def chat_json(self, messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        self.direct = messages
        return self.bad

    def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        payload = self.bad if self.calls == 1 else self.repair
        return {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}


@pytest.mark.parametrize("repair", [
    {"answer": ""},
    {"answer": "给你讲讲春天的故事。"},
    {"answer": "今天到这里啦", "memory": "今天一起聊了个新话题", "user_memory": "以后优先找小众题材"},
])
def test_only_successful_repair_may_write_automatic_notes(tmp_path: Path, repair: dict[str, Any]) -> None:
    ai = AnswerModel(repair)
    service, _ = make_service(tmp_path, ai)
    queued = service.enqueue({"id": "viewer"}, "聊聊最近的趣事", action_key="recall-repair")
    service.run_job(queued["job"]["id"])
    run = service.get_run(queued["run"]["id"], "viewer")
    assert ai.calls == 2 and run is not None
    assert (run["status"] == "completed") == bool(repair["answer"])
    assert "没有交付成功" not in service.get_global_memory()
    assert ("今天一起聊了个新话题" in service.get_global_memory()) == bool(repair.get("memory"))
    saved = [note["content"] for note in service.user_memory.list_memories("viewer")]
    assert saved == ([repair["user_memory"]] if "user_memory" in repair else [])
    assert "小众题材" not in json.dumps(run.get("result"), ensure_ascii=False)


@pytest.mark.parametrize("defer", [False, True])
def test_empty_direct_answer_has_no_side_effects_or_privileged_recall(tmp_path: Path, defer: bool) -> None:
    ai = AnswerModel({})
    service, _ = make_service(tmp_path, ai)
    assert service.append_global_memory("最近小寻重温了怪谈。")
    before = service.get_global_memory()
    pending: dict[str, Any] = {}
    with pytest.raises(AgentAIError):
        service._compose_conversation(
            "给我讲个故事", [], {"items": [{"title": "奇闻夜谈"}]},
            user_id="viewer", pending_memories=pending if defer else None,
        )
    assert not pending and before == service.get_global_memory()
    assert not service.user_memory.list_memories("viewer")
    for value in ["重温了怪谈", "奇闻夜谈"]:
        assert all(value not in m["content"] for m in ai.direct if m["role"] == "system")
        assert any(value in m["content"] for m in ai.direct if m["role"] == "user")


def test_cancel_after_research_drops_both_auto_notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.jobs import JobActor

    ai = AnswerModel({"answer": "这是个好故事", "memory": "这次留下了一段趣事", "user_memory": "喜欢短篇故事"})
    service, _ = make_service(tmp_path, ai)
    queued = service.enqueue({"id": "viewer"}, "小寻的趣事", action_key="cancel-autosave")
    job_id = queued["job"]["id"]
    original = service._agentic_research

    def cancel_before_completion(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = original(*args, **kwargs)
        assert result["answer"] == "这是个好故事"
        service.runtime.jobs.web.control.job_action({"job_id": job_id, "action": "cancel"}, JobActor("viewer"))
        return result

    monkeypatch.setattr(service, "_agentic_research", cancel_before_completion)
    service.run_job(job_id)
    run = service.get_run(queued["run"]["id"], "viewer")
    assert run and run["status"] == "canceled"
    assert not service.get_global_memory() and not service.user_memory.list_memories("viewer")


@pytest.mark.parametrize(("first", "second"), [
    ("甲账号", "乙账号"), ("a/b", "a_b"), ("user:1", " user:1 "), ("a" * 120 + "1", "a" * 120 + "2"),
])
def test_distinct_owner_keys_cannot_read_overwrite_or_clear_one_another(tmp_path: Path, first: str, second: str) -> None:
    service, _ = make_service(tmp_path)
    store = service.user_memory
    saved = store.save_memory(first, "假期希望多看运动番")
    assert saved and not store.list_memories(second)
    assert store.save_memory(second, "想补完科幻电影")
    assert store.delete_memory(second, memory_id=saved["id"]) == 0
    store.clear_memories(second)
    assert store.list_memories(first) == [saved]


def test_personal_notes_across_concurrent_services_keep_legacy_owner_key(tmp_path: Path) -> None:
    services = [make_service(tmp_path) for _ in range(3)]
    owner = "account-87"
    repo = services[0][1]
    key = "agent_user_memory:" + owner
    repo.set_meta(key, json.dumps({"entries": [{"id": "old", "content": "之前写下的约定"}]}))
    entries = [f"genre{index} show{index}" for index in range(20)]
    stores = [service.user_memory for service, _ in services]
    with ThreadPoolExecutor(max_workers=5) as pool:
        assert all(pool.map(lambda i: stores[i % len(stores)].save_memory(owner, entries[i]), range(len(entries))))
    assert {r["content"] for r in json.loads(repo.get_meta(key))["entries"]} == {*entries, "之前写下的约定"}


def test_meta_update_rolls_back_when_transform_raises(tmp_path: Path) -> None:
    _, repo = make_service(tmp_path)
    repo.set_meta("example", "prior")

    def fail(_current: str) -> str:
        raise ValueError("incomplete record")

    with pytest.raises(ValueError, match="incomplete record"):
        repo.update_meta("example", fail)
    assert repo.get_meta("example") == "prior"
    repo.update_meta("example", lambda s: s + "-complete")
    assert repo.get_meta("example") == "prior-complete"


def test_full_pin_limit_cannot_report_an_evicted_write_as_saved(tmp_path: Path) -> None:
    from ab_monitor.agents.memory import MAX_USER_MEMORIES

    service, repo = make_service(tmp_path)
    store = service.user_memory
    key = "agent_user_memory:owner"
    existing = [{"id": f"legacy{i}", "content": f"note{i}", "pinned": True} for i in range(MAX_USER_MEMORIES)]
    repo.set_meta(key, json.dumps({"entries": existing}))
    before = repo.get_meta(key)
    assert store.save_memory("owner", "这是尚未置顶的约定") is None
    assert repo.get_meta(key) == before
    assert store.save_memory("owner", "note3") is not None
    assert len(store.list_memories("owner")) == MAX_USER_MEMORIES


def test_bad_historical_dates_do_not_block_recall_or_rewrite_rows(tmp_path: Path) -> None:
    service, repo = make_service(tmp_path)
    key = "agent_user_memory:owner"
    raw = json.dumps({"entries": [
        {"id": "one", "content": "偏好日语原声", "created_at": "unknown"},
        {"id": "two", "content": "本周想看音乐动画", "updated_at": 1e200},
    ]})
    repo.set_meta(key, raw)
    context = service._combined_memory_block(user_id="owner")
    assert "偏好日语原声" in context and "本周想看音乐动画" in context
    assert repo.get_meta(key) == raw


@pytest.mark.parametrize("personal", ["周六看电影", {"content": "周六看电影"}, [{"text": "周六看电影"}]])
def test_personal_copy_in_public_field_stays_private(tmp_path: Path, personal: Any) -> None:
    service, _ = make_service(tmp_path)
    service._accept_notes(
        {"memory": "新约定，周六看电影！", "user_memory": personal}, None, user_id="owner", thread_id="one",
    )
    assert service.get_global_memory() == ""
    assert "周六看电影" in service._combined_memory_block(user_id="owner")
    assert "周六看电影" not in service._combined_memory_block(user_id="other")


@pytest.mark.parametrize("private", [
    "用户说：「周末去海边。」", "這位使用者剛才告訴我一件事", "访客留言：本周计划出门", "會員傳來的訊息如下",
    "利用者がこう言った「また明日」", "視聴者からのメッセージ", "このユーザーが話したこと",
    "The viewer just told me about a trip", "The user said they would be back",
    "Their chat message was about the weather", "Viewer: A quiet afternoon",
    "最近交换了联系方式：example", "家庭地址在示例街道", "聯絡電話在便條上",
    "Ｓｅｓｓｉｏｎ  ＩＤ 是测试值", "access key = sample", "new refresh_token = sample",
    "A1b2C3d4 E5f6G7h8 I9j0K1l2", "Example_AB12 CD34_EF56 GH78_IJ90",
    "user id = sample", "service at 2001:4000::1", "更新地址 [2001:4000::42]",
    "訪客最近特別喜歡日常動畫。", "這位使用者偏好晚上看番。", "用戶今天透露暱稱為範例。", "帳號為虛構範例",
    "通訊地址是測試公園。", "觀眾想看紀錄片", "目前密 碼剛剛更換", "用戶的驗證碼在信裡",
    "ユーザー名はサンプルです", "この利用者は恋愛アニメが好き", "視聴者のお気に入りは短編映画",
    "私の名前はサンプルです。", "パスワードを変更した。", "メー\u200bルアドレスがある。", "連絡先を聞いた。",
    "My name is Example", "He lives in Example City.", "Her favourite genre is mystery",
    "The viewer’s name is Sample", "I work at Sample", "My home address is Sample Street.",
    "The user prefers animation", "My birthday is in July", "Name: Example", "Contact number: test",
    "A P I _ K e y = example", "new pass word", "ポストに認証コードが届いた",
    "A" * 30, "＋４４（００）１２３４－５６７８", "新しい話題。" * 30 + "私の住所は架空の場所です。",
])
def test_shared_privacy_applies_on_append_automatic_save_and_historical_read(tmp_path: Path, private: str) -> None:
    from ab_monitor.agents.memory_context import automatic_notes

    service, repo = make_service(tmp_path)
    stored = f"[01-01] {private}\n[01-02] 小寻看完了一部电影。"
    repo.set_meta(AGENT_MEMORY_META_KEY, stored)
    assert not service.append_global_memory(private)
    assert "memory" not in automatic_notes({"memory": private}, "one")
    assert service.get_global_memory() == "[01-02] 小寻看完了一部电影。"
    assert repo.get_meta(AGENT_MEMORY_META_KEY) == stored


@pytest.mark.parametrize("public", [
    "小寻又发现一部治愈系动画。", "小尋今天又重看了一部電影。", "小尋は週末に新しいアニメを見た。",
    "Xiaoxun just finished a comedy.", "The latest episode had a very surprising ending.",
    "A quiet evening with a book and a warm drink.", "We watched a new film together.",
    "The latest review said the ending was touching.",
    "After episode 6 the group discussed their next movie.",
    "The film starts at 10:07:22 and ends at noon.",
    "2026 年重温了第 2 季。最喜欢第 7 和第 9 集。",
    "Xiaoxun rewatched the first season of the series this spring.",
])
def test_regular_words_in_shared_updates_are_not_one_long_identifier(tmp_path: Path, public: str) -> None:
    from ab_monitor.agents.memory_context import automatic_notes

    service, _ = make_service(tmp_path)
    assert automatic_notes({"memory": public}, "one") == {"memory": public}
    assert service.append_global_memory(public)
    assert public in service._combined_memory_block(user_id="two")


@pytest.mark.parametrize("path", [
    "/Users/Example Person/Private Stuff/file.mkv",
    r"C:\Users\Example Person\Private Stuff\video.mp4",
    r"\\share\Example Person\Private Stuff\video.mp4",
    "/mnt/图像 档案/Private Stuff/video.mkv",
])
def test_shared_update_never_retains_part_of_a_spaced_path(tmp_path: Path, path: str) -> None:
    service, _ = make_service(tmp_path)
    assert service.append_global_memory("周末检查了目录 " + path + "，重温了几部老片。")
    memory = service.get_global_memory()
    assert "本地路径" in memory and "重温了几部老片" in memory
    assert not any(token in memory for token in ("Example", "Person", "Stuff", "Private", "档案", "file.", "video."))


def test_automatic_shared_text_is_compared_before_clipping() -> None:
    from ab_monitor.agents.memory_context import automatic_notes

    note = "在每个月的第二个周二去公园参加读书会"
    text = "今天看完老片。" * 25 + note
    assert len(text) > 160
    assert "memory" not in automatic_notes({"memory": text, "user_memory": {"text": note}}, "one")


@pytest.mark.parametrize("address", ["2001:db8::1", "[2001:db8::42]", "[fd00::1]:8080"])
def test_private_ipv6_will_not_be_exposed_in_shared_notes(tmp_path: Path, address: str) -> None:
    service, _ = make_service(tmp_path)
    assert service.append_global_memory(f"检查周末的投影服务 {address}")
    assert "内网地址" in service.get_global_memory()
    assert address not in service.get_global_memory()
