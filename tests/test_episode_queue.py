from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ab_monitor.services.episode_queue import EpisodeQueuePrioritizer


class FakeRepository:
    def __init__(self) -> None:
        self.lease = True
        self.released: list[str] = []
        self.audits: list[tuple[Any, ...]] = []
        self.records: dict[tuple[str, str], Any] = {}

    def acquire_lease(self, key: str, owner: str, seconds: float) -> bool:
        return self.lease

    def release_lease(self, key: str, owner: str) -> None:
        self.released.append(key)

    def record_audit(self, *args: Any, **kwargs: Any) -> None:
        self.audits.append((args, kwargs))

    def set_cache(self, namespace: str, key: str, value: Any, *, ts: float | None = None) -> None:
        self.records[(namespace, key)] = value


class FakeCache:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], Any] = {}
        self.now = 0.0

    def get(self, namespace: str, key: str, ttl: int) -> Any | None:
        return self.entries.get((namespace, key))

    def set(self, namespace: str, key: str, value: Any) -> None:
        self.entries[(namespace, key)] = value


class FakeQb:
    def __init__(self, torrents: list[dict[str, Any]]) -> None:
        self.torrent_list = torrents
        self.topped: list[str] = []
        self.failures: set[str] = set()

    def torrents(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self.torrent_list]

    def top_priority(self, torrent_hash: str) -> None:
        if torrent_hash in self.failures:
            raise RuntimeError("topPrio failed")
        self.topped.append(torrent_hash)


def episode(
    torrent_hash: str,
    state: str = "queuedDL",
    *,
    progress: float = 0.0,
    added_on: float = 0.0,
) -> dict[str, Any]:
    return {"hash": torrent_hash, "state": state, "progress": progress, "added_on": added_on}


def prioritizer(
    torrents: list[dict[str, Any]],
    *,
    services: dict[str, Any] | None = None,
    now: float = 1_000_000.0,
) -> tuple[EpisodeQueuePrioritizer, FakeQb, FakeRepository, FakeCache]:
    repository = FakeRepository()
    cache = FakeCache()
    qb = FakeQb(torrents)
    capabilities = SimpleNamespace(
        qb=qb,
        cache=cache,
        configuration=SimpleNamespace(private_payload=lambda: {"services": dict(services or {})}),
    )
    runtime = SimpleNamespace(episode_queue=capabilities, repository=repository)
    service = EpisodeQueuePrioritizer(runtime, clock=lambda: now)
    return service, qb, repository, cache


def test_fresh_queued_task_is_prioritized_once() -> None:
    now = 1_000_000.0
    service, qb, repository, cache = prioritizer(
        [episode("fresh", added_on=now - 3600), episode("older-queued", added_on=now - 10 * 24 * 60 * 60)]
    )

    status = service.run_once(owner="worker", force=True)

    assert status["status"] == "bumped"
    assert status["bumped"] == 1
    assert qb.topped == ["fresh"]
    assert cache.entries[("episode_queue_priority", "fresh")] is not None
    assert repository.released == ["episode-queue-priority"]
    assert len(repository.audits) == 1

    service.run_once(owner="worker", force=True)
    assert qb.topped == ["fresh"], "second cycle must not re-bump the same task"


def test_old_backlog_and_nonqueued_states_are_untouched() -> None:
    now = 1_000_000.0
    service, qb, _repository, _cache = prioritizer(
        [
            episode("week-old", added_on=now - 7 * 24 * 60 * 60),
            episode("no-timestamp"),
            episode("active", state="downloading", added_on=now - 60),
            episode("paused", state="pausedDL", added_on=now - 60),
            episode("done", state="queuedDL", progress=0.9999999, added_on=now - 60),
        ]
    )

    status = service.run_once(owner="worker", force=True)

    assert status == {"version": 1, "status": "idle", "updated_at": now, "eligible": 0, "bumped": 0, "errors": 0}
    assert qb.topped == []


def test_per_cycle_limit_and_oldest_first_order() -> None:
    now = 1_000_000.0
    from ab_monitor.services.episode_queue import BUMP_LIMIT_PER_CYCLE

    fresh = [episode(f"h{index:02d}", added_on=now - 60 * (20 - index)) for index in range(20)]
    service, qb, _repository, _cache = prioritizer(fresh)

    status = service.run_once(owner="worker", force=True)

    assert status["eligible"] == 20
    assert len(qb.topped) == BUMP_LIMIT_PER_CYCLE
    assert qb.topped[0] == "h00"
    assert qb.topped[-1] == "h15"


def test_disabled_flag_and_lease_loss_are_noops() -> None:
    now = 1_000_000.0
    service, qb, _repository, _cache = prioritizer(
        [episode("fresh", added_on=now - 60)],
        services={"episode_queue_priority_enabled": False},
    )
    assert service.run_once(owner="worker", force=True)["status"] == "disabled"
    assert qb.topped == []

    service2, qb2, repository2, _cache2 = prioritizer([episode("fresh", added_on=now - 60)])
    repository2.lease = False
    assert service2.run_once(owner="worker", force=True)["status"] == "lease_busy"
    assert qb2.topped == []


def test_top_priority_errors_are_counted_without_aborting() -> None:
    now = 1_000_000.0
    service, qb, repository, cache = prioritizer(
        [episode("bad", added_on=now - 60), episode("good", added_on=now - 30)]
    )
    qb.failures.add("bad")

    status = service.run_once(owner="worker", force=True)

    assert status["status"] == "errors"
    assert status["errors"] == 1
    assert status["bumped"] == 1
    assert qb.topped == ["good"]
    assert ("episode_queue_priority", "bad") not in cache.entries
    assert repository.records[("episode_queue_priority", "last")]["errors"] == 1
