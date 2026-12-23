from types import SimpleNamespace

from ab_monitor.worker import Worker


def _worker(row):
    queries = SimpleNamespace(
        get=lambda job_id: row,
        find=lambda predicate, *, statuses=None: [row] if statuses is None or row.get("status") in statuses else [],
    )
    subtitles = SimpleNamespace(_jobs=lambda: SimpleNamespace(queries=queries))
    calls = []

    def enqueue(owner_id, thread_id, prompt, context, **kwargs):
        calls.append((owner_id, thread_id, prompt, context, kwargs))
        return {"ok": True, "job": {"id": "followup-job"}}

    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(ai_subtitles=subtitles)
    worker.agent = SimpleNamespace(enqueue_followup=enqueue)
    return worker, calls


def test_subtitle_followup_notifies_success_failure_and_cancel_in_same_thread() -> None:
    for status in ("succeeded", "failed", "canceled"):
        row = {
            "id": "sub-1",
            "type": "ai_subtitle_batch",
            "status": status,
            "title": "AI 字幕 · 测试作品 全集",
            "message": f"合成 {status}",
            "error": "合成错误" if status == "failed" else "",
            "payload": {"agent_followup": {"owner_id": "u1", "thread_id": "t1", "run_id": "r1"}},
            "aisubs_batch": {"total_episodes": 3, "succeeded_episodes": 2, "failed_episodes": 1},
        }
        worker, calls = _worker(row)
        assert worker._enqueue_agent_subtitle_followup("sub-1", row) is True
        owner, thread, prompt, context, _kwargs = calls[0]
        assert (owner, thread) == ("u1", "t1")
        assert context["status"] == status
        assert context["succeeded_episodes"] == 2
        assert "不要重新提交翻译" in prompt


def test_subtitle_followup_ignores_nonterminal_or_missing_callback() -> None:
    row = {"id": "sub-1", "type": "ai_subtitle", "status": "running", "payload": {}}
    worker, calls = _worker(row)
    assert worker._enqueue_agent_subtitle_followup("sub-1", row) is False
    assert calls == []


def test_retry_scan_includes_terminal_subtitle_jobs() -> None:
    row = {
        "id": "sub-1",
        "type": "ai_subtitle",
        "status": "failed",
        "title": "AI 字幕 · 测试作品 第 1 集",
        "message": "失败",
        "error": "合成错误",
        "payload": {"agent_followup": {"owner_id": "u1", "thread_id": "t1", "run_id": "r1"}},
    }
    worker, calls = _worker(row)
    worker.last_agent_followup_retry = 0
    worker.quark = SimpleNamespace(jobs=SimpleNamespace(queries=SimpleNamespace(find=lambda *_args, **_kwargs: [])))
    worker.agent.repository = SimpleNamespace(get_agent_run_by_action=lambda *_args: None)
    worker.retry_agent_fetch_followups()
    assert len(calls) == 1
    assert calls[0][1] == "t1"
