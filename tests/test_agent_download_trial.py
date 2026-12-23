from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from ab_monitor.agents.download_trial import run_download_trial
from ab_monitor.capabilities.agent import AgentDownloadOperations, AgentTrialOperations
from ab_monitor.capabilities.external import external_execution

HASH = "a" * 40
SAVE = "/downloads/Show/Season 1"


@dataclass
class TrialDriver:
    initial: list[dict[str, Any]] = field(default_factory=list)
    after_add: list[dict[str, Any] | None] = field(default_factory=list)
    tagged: bool = True
    row: dict[str, Any] | None = None
    deleted: list[tuple[str, bool]] = field(default_factory=list)
    cleared: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)

    def submit(self, tag: str) -> str:
        self.tags.append(tag)
        return "Ok."

    def torrents(self) -> list[dict[str, Any]]:
        if not self.tags:
            return self.initial
        if self.after_add:
            candidate = self.after_add.pop(0)
            self.row = dict(candidate) if candidate is not None else None
            if self.tagged and self.row is not None:
                self.row["tags"] = f"unrelated,{self.tags[-1]}"
        return [self.row] if self.row else []

    def delete(self, digest: str, delete_files: bool) -> None:
        self.deleted.append((digest, delete_files))
        self.row = None

    def run(self):
        def unused(*args):
            pytest.fail(f"Unexpected qB action {args}")

        trial = AgentTrialOperations(unused, unused, self.cleared.append, lambda actual, expected: actual == expected)
        qb = AgentDownloadOperations(
            self.torrents, unused, unused, unused, unused, unused, self.delete, unused, unused, trial
        )
        return run_download_trial(qb, trial, HASH, SAVE, self.submit, window=0, poll=0.01)


def metadata_row(**updates: Any) -> dict[str, Any]:
    return {
        "hash": HASH, "name": "Show", "save_path": SAVE, "content_path": "", "state": "metaDL",
        "downloaded": 0, "progress": 0.0, "dlspeed": 0, "num_complete": 0, "added_on": 1,
        **updates,
    }


def test_trial_removes_only_metadata_only_task_without_deleting_files():
    driver = TrialDriver(after_add=[metadata_row(), metadata_row()])
    result = driver.run()
    assert result.may_try_next and result.winner is None
    assert driver.deleted == [(HASH, False)]
    assert driver.cleared == driver.tags


@pytest.mark.parametrize(
    ("row", "tagged"),
    [
        (None, True),
        (metadata_row(dlspeed=100, state="downloading", tags="another-owner"), False),
        (metadata_row(dlspeed=100, state="downloading", save_path="/downloads/Other"), True),
        (metadata_row(state="stalledDL", content_path=SAVE + "/Show.mkv"), True),
        (metadata_row(downloaded=2048), True),
        (metadata_row(downloaded=None), True),
        (metadata_row(downloaded=False), True),
        (metadata_row(content_path=None), True),
    ],
)
def test_trial_never_deletes_or_claims_unconfirmed_or_file_bearing_tasks(row, tagged):
    driver = TrialDriver(after_add=[row], tagged=tagged)
    result = driver.run()
    assert result.winner is None
    assert driver.deleted == []


@pytest.mark.parametrize(
    "latest",
    [
        metadata_row(added_on=2),
        metadata_row(content_path=SAVE + "/Episode.mkv"),
        metadata_row(downloaded=1024),
        metadata_row(num_complete=1),
    ],
)
def test_trial_rechecks_task_fingerprint_and_progress_before_cleanup(latest):
    driver = TrialDriver(after_add=[metadata_row(), latest])
    result = driver.run()
    assert not result.may_try_next
    assert driver.deleted == []
    assert driver.cleared == []


def test_trial_does_not_submit_over_a_preexisting_hash():
    driver = TrialDriver(initial=[metadata_row()])
    result = driver.run()
    assert result.verdict == "相同任务已存在"
    assert driver.tags == driver.deleted == []



def test_trial_leaves_the_task_when_execution_is_revoked_during_recheck():
    driver = TrialDriver(after_add=[metadata_row(), metadata_row()])

    def checkpoint():
        if driver.tags and not driver.after_add:
            raise InterruptedError("trial authorization revoked")

    with pytest.raises(InterruptedError, match="authorization revoked"), external_execution(checkpoint):
        driver.run()
    assert driver.deleted == driver.cleared == []
