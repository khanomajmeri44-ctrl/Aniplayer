import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.agents.run_scope import scope_denial
from ab_monitor.jobs import JobActor, JobSubmission
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from ab_monitor.services.quark import QuarkCliService
from ab_monitor.worker import Worker
from agent_test_support import AutonomousMonitor, FakeLegacy, runtime_with_jobs
from job_domain_test_support import build_job_service, read_job_rows, seed_job_store


class ScriptedModel:
    def __init__(self, calls):
        self.calls = calls
        self.tool_rounds = 0

    def available(self):
        return True

    def chat_tools(self, messages, tools, *args, **kwargs):
        if tools:
            self.tool_rounds += 1
            if self.tool_rounds <= len(self.calls):
                name, arguments = self.calls[self.tool_rounds - 1]
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"c{self.tool_rounds}", "type": "function",
                     "function": {"name": name, "arguments": arguments}}
                ]}
        return {"role": "assistant", "content": '{"answer":"已完成核对","items":[]}'}

    def parse_json_content(self, content):
        return json.loads(content)


def make_service(tmp_path, model=None):
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor({"answer": "已核对", "items": []})
    if model is not None:
        monitor.model = model
    return AgentService(runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy()))


def complete_fetch(jobs, thread_id):
    submission = jobs.submit(JobSubmission(
        "quark_netdisk_fetch", "fetch", JobActor("owner"),
        payload={"title": "目标作品", "folder": "/target",
                 "agent_followup": {"owner_id": "owner", "thread_id": thread_id}},
    ))
    job_id = submission.job["id"]
    claim = jobs.claim(job_id, "quark_netdisk_fetch")
    assert claim.ok
    assert jobs.complete(job_id, token=claim.token, result={"files_downloaded": 1, "total_videos": 1}).ok
    return job_id


def test_fifty_deferred_followups_do_not_block_old_eligible_followup(tmp_path):
    service = make_service(tmp_path)
    eligible_thread = service.create_thread("owner")["id"]
    busy_thread = service.create_thread("owner")["id"]
    jobs = build_job_service()
    old_job_id = complete_fetch(jobs, eligible_thread)
    old = jobs.get(old_job_id)
    old["completed_at"] = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    jobs_rows = read_job_rows(jobs)
    jobs_rows[old_job_id] = old
    for index in range(50):
        job_id = f"busy-{index}"
        jobs_rows[job_id] = {
            **old,
            "id": job_id,
            "completed_at": datetime.now(UTC).isoformat(),
            "payload": {
                **old["payload"],
                "agent_followup": {"owner_id": "owner", "thread_id": busy_thread},
            },
        }
    seed_job_store(jobs, jobs_rows)
    service.enqueue({"id": "owner"}, "busy", thread_id=busy_thread, action_key="busy")
    worker = Worker.__new__(Worker)
    worker.agent = service
    worker.quark = SimpleNamespace(jobs=SimpleNamespace(queries=jobs))
    assert len(jobs.find(lambda row: True)) == 51
    worker.last_agent_followup_retry = 0.0
    worker.retry_agent_fetch_followups()
    run = service.repository.get_agent_run_by_action("owner", f"agent-followup:{old_job_id}")
    assert run and run["job_id"]
    assert run["thread_id"] == eligible_thread


@pytest.mark.parametrize("season", ["第二季", "Season 02", "S02"])
def test_backfill_rejects_explicit_wrong_season_in_folder(season):
    args = {"folder": f"/目标作品/{season}", "files": ["目标作品 - 02.mkv"]}
    scope = {"backfill": True, "backfill_title": "目标作品 第一季",
             "backfill_episode": "2", "backfill_bangumi_id": 7}
    assert "季度" in scope_denial("quark_netdisk_fetch", args, scope)


@pytest.mark.parametrize("selection", ["ambiguous", "exact", "wrong-season", "unique", "unique-wrong"])
def test_backfill_binds_inventory_path_before_queue_and_fetch(tmp_path, monkeypatch, selection):
    filename = "目标作品 - 02.mkv"
    first = f"/目标作品/Season 01/{filename}"
    second = f"/目标作品/第二季/{filename}"
    requested = {"exact": first, "wrong-season": second}.get(selection, filename)
    args = {"folder": "/目标作品", "title": "目标作品", "files": [requested]}
    service = make_service(tmp_path, ScriptedModel([("quark_netdisk_fetch", json.dumps(args))]))
    jobs = build_job_service()
    quark = QuarkCliService(SimpleNamespace(
        repository=service.repository, quark=SimpleNamespace(), jobs=jobs.capabilities(),
    ))
    monkeypatch.setattr(quark, "settings", lambda: SimpleNamespace(enabled=True))
    tree = {
        "/目标作品": [{"filename": "Season 01"}, {"filename": "第二季"}],
        "/目标作品/Season 01": [{"filename": filename, "size": 1}],
        "/目标作品/第二季": [{"filename": filename, "size": 2}],
    }
    if selection == "unique":
        tree["/目标作品/第二季"] = []
    elif selection == "unique-wrong":
        tree["/目标作品/Season 01"] = []
    monkeypatch.setattr(quark, "_webdav_list_dir", lambda folder: tree[folder])
    monkeypatch.setattr(service, "quark", quark)
    service._agentic_research(
        {"research_depth": "quick"}, "只补目标作品第一季第 2 集", [],
        user_id="owner", backfill=True,
        backfill_detail={"bangumi_id": 7, "title": "目标作品 第一季", "episode": "2"},
        principal={"permissions": frozenset({"download.retry"})},
    )
    submitted = jobs.find(lambda row: row["type"] == "quark_netdisk_fetch")
    if selection not in {"exact", "unique"}:
        assert submitted == []
        return
    assert len(submitted) == 1
    payload = submitted[0]["payload"]
    assert payload["files"] == [first]
    monkeypatch.setattr(quark, "_ensure_disk_space", lambda *args: None)
    downloads = []

    def download(remote, output, *, expected_size, **kwargs):
        downloads.append(remote)
        path = Path(output) / filename
        path.write_bytes(b"x" * expected_size)
        return str(path)

    monkeypatch.setattr(quark, "_webdav_download", download)
    result = quark.netdisk_fetch_to_dir(payload["folder"], str(tmp_path), selected_files=payload["files"])
    assert downloads == [first]
    assert result["files_downloaded"] == 1

    tree["/目标作品/Season 01"] = []
    tree["/目标作品/第二季"] = [{"filename": filename, "size": 2}]
    with pytest.raises(ValueError, match="已不存在"):
        quark.netdisk_fetch_to_dir(payload["folder"], str(tmp_path), selected_files=payload["files"])
    assert downloads == [first]
