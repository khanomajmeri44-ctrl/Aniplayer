from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from ab_monitor.services.watch_room_sync import RoomSync
from ab_monitor.services.watch_rooms import WatchRoomError, WatchRoomService
from runtime_test_support import identity_for


class FakeWebSocket:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.closed = False

    async def receive_text(self) -> str:
        return await self.incoming.get()

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000) -> None:
        del code
        self.closed = True


async def wait_for_message(socket: FakeWebSocket, message_type: str) -> dict[str, Any]:
    for _ in range(100):
        for message in socket.sent:
            if message.get("type") == message_type:
                return message
        await asyncio.sleep(0.01)
    raise AssertionError(f"message {message_type!r} was not delivered")


def test_watch_room_host_is_authoritative_and_guests_receive_state() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        host = {"id": "host", "username": "owner"}
        guest = {"id": "guest", "username": "viewer"}
        room = await service.create(
            host,
            name="Friday watch",
            title="Episode 3",
            bangumi_id=7,
            episode=3,
            file=0,
        )
        host_socket = FakeWebSocket()
        guest_socket = FakeWebSocket()
        host_task = asyncio.create_task(service.connect(room["id"], host, host_socket))  # type: ignore[arg-type]
        guest_task = asyncio.create_task(service.connect(room["id"], guest, guest_socket))  # type: ignore[arg-type]
        try:
            assert (await wait_for_message(host_socket, "room"))["role"] == "host"
            assert (await wait_for_message(guest_socket, "room"))["role"] == "guest"
            await host_socket.incoming.put(
                json.dumps(
                    {
                        "type": "state",
                        "position": 123.5,
                        "duration": 1_400,
                        "playing": True,
                        "buffering": False,
                        "playback_rate": 1.0,
                    }
                )
            )
            state = await wait_for_message(guest_socket, "state")
            assert state["position"] == 123.5
            assert state["playing"] is True

            before = len([message for message in host_socket.sent if message.get("type") == "state"])
            await guest_socket.incoming.put(
                json.dumps({"type": "state", "position": 999, "playing": False})
            )
            await asyncio.sleep(0.03)
            after = len([message for message in host_socket.sent if message.get("type") == "state"])
            assert after == before
        finally:
            host_task.cancel()
            guest_task.cancel()
            await asyncio.gather(host_task, guest_task, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


def test_watch_room_can_only_be_closed_by_its_host() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        room = await service.create(
            {"id": "host", "username": "owner"},
            name="Room",
            title="Episode",
            bangumi_id=1,
            episode=1,
            file=0,
        )
        with pytest.raises(PermissionError):
            await service.close(room["id"], "someone-else")
        assert (await service.room(room["id"]))["name"] == "Room"
        await service.close(room["id"], "host")
        assert await service.list_rooms() == []

    asyncio.run(scenario())


def test_watch_room_expires_after_host_disconnect_grace_period() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        assert WatchRoomService.HOST_RECONNECT_SECONDS == 24 * 60
        service.HOST_RECONNECT_SECONDS = 0.03
        host = {"id": "host", "username": "owner"}
        guest = {"id": "guest", "username": "viewer"}
        room = await service.create(
            host,
            name="Room",
            title="Episode",
            bangumi_id=1,
            episode=1,
            file=0,
        )
        host_socket = FakeWebSocket()
        guest_socket = FakeWebSocket()
        host_task = asyncio.create_task(service.connect(room["id"], host, host_socket))  # type: ignore[arg-type]
        guest_task = asyncio.create_task(service.connect(room["id"], guest, guest_socket))  # type: ignore[arg-type]
        try:
            await wait_for_message(host_socket, "room")
            await wait_for_message(guest_socket, "room")
            host_task.cancel()
            await asyncio.gather(host_task, return_exceptions=True)
            closed = await wait_for_message(guest_socket, "room_closed")
            assert "24 分钟" in closed["reason"]
            assert await service.list_rooms() == []
        finally:
            guest_task.cancel()
            await asyncio.gather(guest_task, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


def test_host_reconnect_cancels_pending_room_expiry() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        service.HOST_RECONNECT_SECONDS = 0.08
        host = {"id": "host", "username": "owner"}
        room = await service.create(
            host,
            name="Room",
            title="Episode",
            bangumi_id=1,
            episode=1,
            file=0,
        )
        first_socket = FakeWebSocket()
        first_task = asyncio.create_task(service.connect(room["id"], host, first_socket))  # type: ignore[arg-type]
        second_task: asyncio.Task[None] | None = None
        try:
            await wait_for_message(first_socket, "room")
            first_task.cancel()
            await asyncio.gather(first_task, return_exceptions=True)
            await asyncio.sleep(0.02)
            second_socket = FakeWebSocket()
            second_task = asyncio.create_task(service.connect(room["id"], host, second_socket))  # type: ignore[arg-type]
            await wait_for_message(second_socket, "room")
            await asyncio.sleep(0.1)
            assert (await service.room(room["id"]))["host_connected"] is True
        finally:
            first_task.cancel()
            if second_task:
                second_task.cancel()
                await asyncio.gather(second_task, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


def test_creating_a_new_room_replaces_the_hosts_old_room() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        host = {"id": "host", "username": "owner"}
        guest = {"id": "guest", "username": "viewer"}
        first = await service.create(
            host,
            name="First",
            title="Episode 1",
            bangumi_id=1,
            episode=1,
            file=0,
        )
        guest_socket = FakeWebSocket()
        guest_task = asyncio.create_task(service.connect(first["id"], guest, guest_socket))  # type: ignore[arg-type]
        try:
            await wait_for_message(guest_socket, "room")
            second = await service.create(
                host,
                name="Second",
                title="Episode 2",
                bangumi_id=1,
                episode=2,
                file=0,
            )
            closed = await wait_for_message(guest_socket, "room_closed")
            assert closed["reason"] == "房主创建了新房间"
            rooms = await service.list_rooms()
            assert [room["id"] for room in rooms] == [second["id"]]
        finally:
            guest_task.cancel()
            await asyncio.gather(guest_task, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


def test_host_move_adopts_room_episode_and_notifies_guests() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        host = {"id": "host", "username": "owner"}
        guest = {"id": "guest", "username": "viewer"}
        room = await service.create(
            host,
            name="Room",
            title="Episode 3",
            bangumi_id=7,
            episode=3,
            file=0,
        )
        host_socket = FakeWebSocket()
        host_task = asyncio.create_task(service.connect(room["id"], host, host_socket))  # type: ignore[arg-type]
        guest_socket = FakeWebSocket()
        guest_task = asyncio.create_task(service.connect(room["id"], guest, guest_socket))  # type: ignore[arg-type]
        try:
            await wait_for_message(host_socket, "room")
            await wait_for_message(guest_socket, "room")
            payload = await service.move(room["id"], "host", bangumi_id=8, episode=1, file=2)
            assert payload["ok"] is True
            assert payload["room"]["bangumi_id"] == 8
            assert payload["room"]["episode"] == 1
            assert payload["room"]["file"] == 2
            # wait_for_message returns the FIRST room message; the guest keeps
            # the welcome message, so poll for the latest one instead.
            moved: dict[str, Any] | None = None
            for _ in range(100):
                moved = next(
                    (message for message in reversed(guest_socket.sent) if message.get("type") == "room"),
                    None,
                )
                if moved and moved["room"]["bangumi_id"] == 8:
                    break
                await asyncio.sleep(0.01)
            assert moved is not None and moved["room"]["bangumi_id"] == 8
            assert moved["role"] == "guest"
            assert moved["state"] is None
            # A room move broadcasts to BOTH clients. Never demote the host
            # to guest or its frontend stops publishing the new episode state.
            host_moved = next(message for message in reversed(host_socket.sent) if message.get("type") == "room")
            assert host_moved["room"]["episode"] == 1
            assert host_moved["role"] == "host"
            assert host_moved["state"] is None
            current = await service.room(room["id"])
            assert (current["bangumi_id"], current["episode"], current["file"]) == (8, 1, 2)
            await host_socket.incoming.put(json.dumps({"type": "state", "position": 72, "playing": True, "media": [7, 3, 0]}))
            await host_socket.incoming.put(json.dumps({"type": "state", "position": 2, "playing": True, "media": [8, 1, 2]}))
            assert (await wait_for_message(guest_socket, "state"))["position"] == 2
        finally:
            guest_task.cancel()
            host_task.cancel()
            await asyncio.gather(guest_task, host_task, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


def test_move_is_host_only_and_rejects_invalid_targets() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        room = await service.create(
            {"id": "host", "username": "owner"},
            name="Room",
            title="Episode",
            bangumi_id=1,
            episode=1,
            file=0,
        )
        with pytest.raises(PermissionError):
            await service.move(room["id"], "someone-else", bangumi_id=2, episode=1, file=0)
        with pytest.raises(WatchRoomError):
            await service.move(room["id"], "host", bangumi_id=0, episode=1, file=0)
        with pytest.raises(WatchRoomError):
            await service.move(room["id"], "host", bangumi_id=1, episode=-1, file=0)
        moved = await service.move(room["id"], "host", bangumi_id=1, episode=0, file=0)
        assert moved["room"]["episode"] == 0
        await service.move(room["id"], "host", bangumi_id=1, episode=1, file=0)
        with pytest.raises(WatchRoomError):
            await service.move("missing-room", "host", bangumi_id=1, episode=1, file=0)
        before = await service.room(room["id"])
        payload = await service.move(room["id"], "host", bangumi_id=1, episode=1, file=0)
        assert payload["ok"] is True
        # A same-target move is a no-op: no churn, no stale-state reset.
        assert payload["room"]["updated_at"] == before["updated_at"]
        await service.close(room["id"], "host")

    asyncio.run(scenario())


def test_move_watch_room_rest_endpoint_enforces_host_permission(tmp_path) -> None:
    from pathlib import Path

    from ab_monitor.config import AppConfig
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    root = Path(__file__).resolve().parents[1]
    config = AppConfig(
        app_releases_dir=tmp_path / "app-releases",
        root_dir=tmp_path,
        legacy_module=root / "ab_bangumi_monitor.py",
        state_db=tmp_path / "state.db",
        frontend_dist=tmp_path / "frontend-dist",
        upload_dir=tmp_path / "uploads",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=1,
        public_https=False,
    )
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup", json={"username": "owner", "password": "correct-password"}
        ).status_code == 200
        runtime = client.app.state.runtime
        identity_for(runtime).create_user("viewer", "viewer-password", ["monitor.view"])

        created = client.post(
            "/api/v1/watch-rooms",
            json={"name": "REST room", "title": "Episode 1", "bangumi_id": 5, "episode": 1, "file": 0},
        )
        assert created.status_code == 200
        room_id = created.json()["room"]["id"]

        moved = client.post(
            f"/api/v1/watch-rooms/{room_id}/move",
            json={"bangumi_id": 6, "episode": 2, "file": 1},
        )
        assert moved.status_code == 200
        assert moved.json()["room"]["bangumi_id"] == 6
        assert moved.json()["room"]["episode"] == 2
        assert moved.json()["room"]["file"] == 1

        target = {"bangumi_id": 6, "episode": 2, "file": 1, "episode_kind": "sp"}
        switched = client.post(f"/api/v1/watch-rooms/{room_id}/move", json=target)
        assert switched.status_code == 200
        assert switched.json()["room"]["episode_kind"] == "sp"
        assert client.get(f"/api/v1/watch-rooms/{room_id}").json()["room"]["episode_kind"] == "sp"
        assert client.get("/api/v1/watch-rooms").json()["rooms"][0]["episode_kind"] == "sp"
        for origin in ("null", "https://[", "https://elsewhere.example"):
            denied = client.post(
                f"/api/v1/watch-rooms/{room_id}/move", headers={"Origin": origin}, json=target,
            )
            assert denied.status_code == 403

        # Schema validation and unknown rooms fail with the right statuses.
        assert (
            client.post(f"/api/v1/watch-rooms/{room_id}/move", json={"bangumi_id": 6, "episode": -1}).status_code
            == 422
        )
        assert (
            client.post("/api/v1/watch-rooms/missing-room-id/move", json={"bangumi_id": 6, "episode": 2}).status_code
            == 404
        )

        # A non-host account can see rooms but must not move them.
        client.post("/api/auth/logout")
        assert client.post(
            "/api/auth/login", json={"username": "viewer", "password": "viewer-password"}
        ).status_code == 200
        assert client.post(
            f"/api/v1/watch-rooms/{room_id}/move",
            json={"bangumi_id": 9, "episode": 3, "file": 0},
        ).status_code == 403
        still = client.get(f"/api/v1/watch-rooms/{room_id}").json()["room"]
        assert (still["bangumi_id"], still["episode"]) == (6, 2)


def test_full_capacity_replacement_and_error_paths() -> None:
    """回归: 容量上限先于销毁判定。旧实现先删房主旧房间再查上限, 满房时
    房主建新房间会先销毁旧房间再抛错——成员收不到 room_closed 也不会被
    断开。修复后: 自有房间替换不占新槽(满房也可重建并正确通知); 无房
    房主在满房时收到上限错误, 存量房间不受影响。"""
    async def scenario() -> None:
        service = WatchRoomService()
        host = {"id": "host", "username": "owner"}
        guest = {"id": "guest", "username": "viewer"}
        others = [{"id": f"p{index}", "username": f"p{index}"} for index in range(service.MAX_ROOMS)]
        filler = {}
        for other in others:
            filler[other["id"]] = await service.create(
                other, name=f"R{other['id']}", title="t", bangumi_id=1, episode=1, file=0,
            )
        # 满房 + 房主无自有房间: 明确的上限错误, 他人房间不受影响。
        with pytest.raises(WatchRoomError):
            await service.create(host, name="HostRoom", title="t", bangumi_id=1, episode=1, file=0)
        assert len(await service.list_rooms()) == service.MAX_ROOMS

        # 腾一个位给房主建房, 客人接入; 再满员。房主重建(替换自有房间)
        # 在满房下必须成功, 且旧房间客人收到 room_closed。
        await service.close(filler[others[0]["id"]]["id"], others[0]["id"])
        first = await service.create(
            host, name="First", title="Episode 1", bangumi_id=1, episode=1, file=0,
        )
        # 房间数回到满员(host 占用腾出的一个位)。
        assert len(await service.list_rooms()) == service.MAX_ROOMS
        guest_socket = FakeWebSocket()
        guest_task = asyncio.create_task(service.connect(first["id"], guest, guest_socket))  # type: ignore[arg-type]
        try:
            await wait_for_message(guest_socket, "room")
            second = await service.create(
                host, name="Second", title="Episode 2", bangumi_id=1, episode=2, file=0,
            )
            closed = await wait_for_message(guest_socket, "room_closed")
            assert closed["reason"] == "房主创建了新房间"
            rooms = await service.list_rooms()
            ids = [room["id"] for room in rooms]
            assert second["id"] in ids and first["id"] not in ids
        finally:
            guest_task.cancel()
            await asyncio.gather(guest_task, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


async def wait_for_sync_phase(socket: FakeWebSocket, phase: str, revision: int | None = None) -> dict[str, Any]:
    for _ in range(100):
        for message in socket.sent:
            if (message.get("type") == "room_sync" and message.get("phase") == phase
                    and (revision is None or message.get("revision") == revision)):
                return message
        await asyncio.sleep(0.01)
    raise AssertionError(f"sync phase {phase!r} was not delivered")


def test_coordinated_room_start_is_host_owned_and_uses_one_future_timestamp() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        owner = {"id": "host", "username": "owner"}
        room = await service.create(owner, name="Together", title="", bangumi_id=7, episode=3, file=0)
        host, guest, legacy = FakeWebSocket(), FakeWebSocket(), FakeWebSocket()
        peers = [(owner, host), ({"id": "guest", "username": "guest"}, guest),
                 ({"id": "legacy", "username": "legacy"}, legacy)]
        tasks = [asyncio.create_task(service.connect(room["id"], user, socket))  # type: ignore[arg-type]
                 for user, socket in peers]
        try:
            for _, socket in peers:
                await wait_for_message(socket, "room")
            for socket in (host, guest):
                await socket.incoming.put(json.dumps({"type": "sync_hello", "version": 1}))
                await wait_for_message(socket, "sync_supported")
            request = {"type": "sync_request", "action": "seek", "position": 50.5,
                       "playing": True, "playback_rate": 1, "media": [7, 3, 0]}
            await guest.incoming.put(json.dumps(request))
            await asyncio.sleep(0.02)
            assert not any(message.get("type") == "room_sync" for message in host.sent)
            await host.incoming.put(json.dumps(request))
            preparing = await wait_for_sync_phase(host, "prepare")
            assert (await wait_for_sync_phase(guest, "prepare")) == preparing
            assert not any(message.get("type") == "room_sync" for message in legacy.sent)
            revision = preparing["revision"]
            assert preparing["position"] == 50.5
            await host.incoming.put(json.dumps({"type": "sync_ready", "revision": revision}))
            await guest.incoming.put(json.dumps({"type": "sync_ready", "revision": revision - 1}))
            await asyncio.sleep(0.02)
            assert not any(message.get("phase") == "start" for message in host.sent)
            await guest.incoming.put(json.dumps({"type": "sync_ready", "revision": revision}))
            started = await wait_for_sync_phase(host, "start", revision)
            assert (await wait_for_sync_phase(guest, "start", revision)) == started
            assert started["start_at"] > started["server_time"]
            assert started["position"] == 50.5
            assert started["media"] == [7, 3, 0]
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("host_ready", [False, True])
def test_coordinated_room_deadline_does_not_wait_indefinitely_for_a_guest(host_ready: bool) -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        owner = {"id": "host", "username": "owner"}
        room = await service.create(owner, name="Together", title="", bangumi_id=7, episode=3, file=0)
        service._rooms[room["id"]].sync.WAIT_SECONDS = 0.12
        service._rooms[room["id"]].sync.HOST_WAIT_SECONDS = 0.24
        host, guest = FakeWebSocket(), FakeWebSocket()
        peers = [(owner, host), ({"id": "guest", "username": "guest"}, guest)]
        tasks = [asyncio.create_task(service.connect(room["id"], user, socket))  # type: ignore[arg-type]
                 for user, socket in peers]
        try:
            for _, socket in peers:
                await wait_for_message(socket, "room")
                await socket.incoming.put(json.dumps({"type": "sync_hello", "version": 1}))
                await wait_for_message(socket, "sync_supported")
            await host.incoming.put(json.dumps({"type": "sync_request", "action": "play", "position": 2, "media": [7, 3, 0]}))
            preparing = await wait_for_sync_phase(host, "prepare")
            if host_ready:
                await host.incoming.put(json.dumps({"type": "sync_ready", "revision": preparing["revision"]}))
                started = await wait_for_sync_phase(guest, "start")
                assert (started["ready_count"], started["expected_count"]) == (1, 2)
            else:
                canceled = await wait_for_sync_phase(guest, "cancel")
                assert canceled["reason"] == "host_not_ready"
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())

def test_coordinated_episode_move_keeps_returning_guests_in_barrier() -> None:
    sync = RoomSync()
    first = sync.begin(
        {"action": "play", "position": 10, "media": [7, 1, 0]},
        (7, 1, 0), "old-host", {"old-host", "guest:1"}, 100,
    )
    assert first is not None
    sync.switch_media({"guest:1"}, 101)
    assert sync.snapshot(101) is None
    second = sync.begin(
        {"action": "play", "position": 0, "media": [7, 2, 0]},
        (7, 2, 0), "new-host", {"new-host"}, 101.1,
    )
    assert second is not None and second["revision"] > first["revision"]
    assert sync.disconnect("guest:1", 101.2) is None
    assert sync.acknowledge(second["revision"], "new-host", 101.3) is None
    assert sync.acknowledge(first["revision"], "guest:1", 101.4) is None
    start = sync.acknowledge(second["revision"], "guest:1", 101.5)
    assert start is not None
    assert (start["phase"], start["ready_count"], start["expected_count"]) == ("start", 2, 2)
    assert start["media"] == [7, 2, 0]
    assert sync.snapshot(102, state_time=102) == start
    assert sync.snapshot(104, state_time=104) is None
    cancel = sync.disconnect("new-host", 101.6)
    assert cancel is not None
    assert (cancel["phase"], cancel["revision"], cancel["reason"]) == ("cancel", second["revision"], "host_disconnected")
    assert sync.snapshot(101.7) == cancel


def test_coordinated_barrier_keeps_receiving_host_ready_with_a_blocked_guest_socket() -> None:
    class SlowSocket(FakeWebSocket):
        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("phase") == "prepare":
                await asyncio.Event().wait()
            await super().send_json(payload)

    async def scenario() -> None:
        service = WatchRoomService()
        owner = {"id": "host", "username": "owner"}
        room = await service.create(owner, name="Together", title="", bangumi_id=7, episode=3, file=0)
        service._rooms[room["id"]].sync.WAIT_SECONDS = 0.25
        host, fast, slow = FakeWebSocket(), FakeWebSocket(), SlowSocket()
        peers = [(owner, host), ({"id": "fast", "username": "fast"}, fast),
                 ({"id": "slow", "username": "slow"}, slow)]
        tasks = [asyncio.create_task(service.connect(room["id"], user, socket))  # type: ignore[arg-type]
                 for user, socket in peers]
        try:
            for _, socket in peers:
                await wait_for_message(socket, "room")
                await socket.incoming.put(json.dumps({"type": "sync_hello", "version": 1}))
                await wait_for_message(socket, "sync_supported")
            await host.incoming.put(json.dumps({"type": "sync_request", "action": "play", "position": 2, "media": [7, 3, 0]}))
            command = await wait_for_sync_phase(host, "prepare")
            for socket in (host, fast):
                await socket.incoming.put(json.dumps({"type": "sync_ready", "revision": command["revision"]}))
            start = await wait_for_sync_phase(fast, "start", command["revision"])
            assert (start["ready_count"], start["expected_count"]) == (2, 3)
            assert start == await wait_for_sync_phase(host, "start", command["revision"])
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


def test_coordinated_cold_host_can_finish_after_the_guest_deadline() -> None:
    sync = RoomSync()
    prepare = sync.begin(
        {"action": "seek", "playing": True, "position": 12, "media": [7, 2, 0]},
        (7, 2, 0), "host", {"host", "guest:1"}, 100,
    )
    assert prepare is not None
    assert sync.expire(prepare["revision"], 108) is None
    assert sync.snapshot(109) == prepare
    start = sync.acknowledge(prepare["revision"], "host", 110)
    assert start is not None
    assert (start["phase"], start["start_at"], start["ready_count"], start["expected_count"]) == ("start", 111, 1, 2)


def test_stalled_socket_writer_releases_room_slot_even_if_reader_never_returns(monkeypatch) -> None:
    from ab_monitor.services.watch_rooms import RoomClient

    class StalledSocket(FakeWebSocket):
        async def send_json(self, payload: dict[str, Any]) -> None:
            await asyncio.Future()

    async def scenario() -> None:
        service = WatchRoomService()
        service.MAX_CONNECTIONS_PER_ROOM = 1
        host = {"id": "host", "username": "owner"}
        room = await service.create(host, name="Room", title="", bangumi_id=7, episode=1, file=0)
        socket = StalledSocket()
        task = asyncio.create_task(service.connect(room["id"], host, socket))  # type: ignore[arg-type]
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=1)
            assert socket.closed
            assert (await service.room(room["id"]))["members"] == 0
            replacement = FakeWebSocket()
            replacement_task = asyncio.create_task(service.connect(room["id"], host, replacement))  # type: ignore[arg-type]
            try:
                assert (await wait_for_message(replacement, "room"))["room"]["members"] == 1
            finally:
                replacement_task.cancel()
                await asyncio.gather(replacement_task, return_exceptions=True)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await service.shutdown()

    monkeypatch.setattr(RoomClient, "SEND_TIMEOUT_SECONDS", 0.02, raising=False)
    asyncio.run(scenario())


def test_last_host_disconnect_freezes_the_timeline_for_current_and_returning_guests() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        owner = {"id": "host", "username": "owner"}
        guest_user = {"id": "guest", "username": "viewer"}
        room = await service.create(owner, name="Room", title="", bangumi_id=7, episode=1, file=0)
        host, guest, late_guest = FakeWebSocket(), FakeWebSocket(), FakeWebSocket()
        tasks = [
            asyncio.create_task(service.connect(room["id"], user, socket))  # type: ignore[arg-type]
            for user, socket in [(owner, host), (guest_user, guest)]
        ]
        try:
            await wait_for_message(host, "room")
            await wait_for_message(guest, "room")
            await host.incoming.put(json.dumps({"type": "state", "position": 72, "playing": True}))
            assert (await wait_for_message(guest, "state"))["playing"]
            tasks[0].cancel()
            await asyncio.gather(tasks[0], return_exceptions=True)
            guest.sent[:] = [message for message in guest.sent if message.get("type") != "state"
                             or not message["playing"]]
            frozen = await wait_for_message(guest, "state")
            assert (frozen["playing"], frozen["buffering"], frozen["position"]) == (False, False, 72.0)
            tasks.append(asyncio.create_task(service.connect(room["id"], guest_user, late_guest)))  # type: ignore[arg-type]
            assert (await wait_for_message(late_guest, "room"))["state"] == frozen
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


def test_host_loss_cancels_a_recent_start_for_guests_still_preparing() -> None:
    sync = RoomSync()
    prepare = sync.begin(
        {"action": "play", "position": 12, "media": [7, 2, 0]},
        (7, 2, 0), "host", {"host", "guest:1"}, 100,
    )
    assert prepare is not None
    assert sync.acknowledge(prepare["revision"], "host", 101) is None
    start = sync.expire(prepare["revision"], 108)
    assert start is not None and start["phase"] == "start"
    cancel = sync.disconnect("host", 110)
    assert cancel is not None and cancel["phase"] == "cancel"
    assert sync.snapshot(111) == cancel


def test_slow_guest_coalesces_ephemeral_state_without_overflow_and_prioritizes_control() -> None:
    class GatedSocket(FakeWebSocket):
        def __init__(self) -> None:
            super().__init__()
            self.gate = asyncio.Event()
            self.first_started = asyncio.Event()
            self.hold_first = True

        async def send_json(self, payload: dict[str, Any]) -> None:
            if self.hold_first and payload.get("type") == "state":
                self.hold_first = False
                self.first_started.set()
                await self.gate.wait()
            await super().send_json(payload)

    async def scenario() -> None:
        service = WatchRoomService()
        host = {"id": "host", "username": "owner"}
        guest = {"id": "guest", "username": "viewer"}
        room = await service.create(host, name="Coalesce", title="Ep 1", bangumi_id=7, episode=1, file=0)
        host_socket = FakeWebSocket()
        guest_socket = GatedSocket()
        host_task = asyncio.create_task(service.connect(room["id"], host, host_socket))  # type: ignore[arg-type]
        guest_task = asyncio.create_task(service.connect(room["id"], guest, guest_socket))  # type: ignore[arg-type]
        try:
            await wait_for_message(host_socket, "room")
            await wait_for_message(guest_socket, "room")
            active_room = service._rooms[room["id"]]
            guest_client = next(c for c in active_room.clients.values() if c.user_id == "guest")
            # Send initial state to pause guest writer on TCP backpressure.
            guest_client.send({"type": "state", "position": 10.0, "playing": True})
            await asyncio.wait_for(guest_socket.first_started.wait(), timeout=1)
            # Flood 60 ephemeral state heartbeats (> CONTROL_QUEUE_MAXSIZE=32) plus a control frame.
            for pos in range(11, 71):
                guest_client.send({"type": "state", "position": float(pos), "playing": True})
            guest_client.send({"type": "pong", "server_time": 1234.0})
            assert not guest_client.overflowed
            guest_socket.gate.set()
            await wait_for_message(guest_socket, "pong")
            await asyncio.sleep(0.03)
            assert not guest_socket.closed
            after_first = [m for m in guest_socket.sent if m.get("type") in {"state", "pong"}]
            # Control frame (pong) jumps ahead of coalesced state; only initial + latest state arrive.
            pong_idx = next(i for i, m in enumerate(after_first) if m["type"] == "pong")
            states = [m["position"] for m in after_first if m["type"] == "state"]
            assert states == [10.0, 70.0]
            assert after_first[pong_idx + 1]["position"] == 70.0
        finally:
            guest_socket.gate.set()
            host_task.cancel()
            guest_task.cancel()
            await asyncio.gather(host_task, guest_task, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


def test_solo_host_room_sync_starts_immediately_without_artificial_lead() -> None:
    sync = RoomSync()
    prepare = sync.begin(
        {"action": "play", "position": 15, "media": [7, 2, 0]},
        (7, 2, 0), "host", {"host"}, 100.0,
    )
    assert prepare is not None
    start = sync.acknowledge(prepare["revision"], "host", 100.5)
    assert start is not None
    assert start["phase"] == "start"
    assert start["start_at"] == 100.5
    assert (start["ready_count"], start["expected_count"]) == (1, 1)


@pytest.mark.parametrize(("episode", "file", "kind"), [(2, 0, "tv"), (1, 1, "tv"), (1, 0, "sp")])
def test_room_move_never_broadcasts_the_last_media_title(episode: int, file: int, kind: str) -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        host = {"id": "host", "username": "owner"}
        room = await service.create(host, name="Matinee", title="Opening act", bangumi_id=7, episode=1, file=0)
        guest_socket = FakeWebSocket()
        guest_task = asyncio.create_task(
            service.connect(room["id"], {"id": "guest", "username": "viewer"}, guest_socket)  # type: ignore[arg-type]
        )
        try:
            await wait_for_message(guest_socket, "room")
            same = await service.move(room["id"], "host", bangumi_id=7, episode=1, file=0)
            assert same["room"]["title"] == "Opening act"
            guest_socket.sent.clear()
            changed = await service.move(
                room["id"], "host", bangumi_id=7, episode=episode, file=file, episode_kind=kind,
            )
            await wait_for_message(guest_socket, "room")
            broadcast = next(msg["room"] for msg in guest_socket.sent if msg["type"] == "room")
            for result in (changed["room"], broadcast):
                assert (result["episode"], result["file"], result.get("episode_kind", "tv")) == (episode, file, kind)
                assert result["name"] == "Matinee"
                assert result["title"] == ""
        finally:
            guest_task.cancel()
            await asyncio.gather(guest_task, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


def test_host_move_across_anime_updates_and_clears_stale_title_without_disrupting_same_media_refresh() -> None:
    async def scenario() -> None:
        service = WatchRoomService()
        host = {"id": "host", "username": "owner"}
        guest = {"id": "guest", "username": "viewer"}
        room = await service.create(
            host, name="Anime Night", title="Anime A · 第 3 集", bangumi_id=7, episode=3, file=0,
        )
        host_socket = FakeWebSocket()
        guest_socket = FakeWebSocket()
        host_task = asyncio.create_task(service.connect(room["id"], host, host_socket))  # type: ignore[arg-type]
        guest_task = asyncio.create_task(service.connect(room["id"], guest, guest_socket))  # type: ignore[arg-type]
        try:
            await wait_for_message(host_socket, "room")
            await wait_for_message(guest_socket, "room")
            # 1) Switch to Anime B with explicit title: room updates and broadcasts to guest.
            moved_b = await service.move(
                room["id"], "host", bangumi_id=12, episode=1, file=0, title="Anime B · 第 1 集",
            )
            assert moved_b["room"]["bangumi_id"] == 12
            assert moved_b["room"]["title"] == "Anime B · 第 1 集"
            for _ in range(100):
                latest = next((m for m in reversed(guest_socket.sent) if m.get("type") == "room"), None)
                if latest and latest["room"]["bangumi_id"] == 12:
                    break
                await asyncio.sleep(0.01)
            assert latest is not None and latest["room"]["title"] == "Anime B · 第 1 集"

            # 2) Switch to Anime C without title: stale Anime B title is cleared instead of lingering.
            moved_c = await service.move(room["id"], "host", bangumi_id=15, episode=2, file=0)
            assert moved_c["room"]["bangumi_id"] == 15
            assert moved_c["room"]["title"] == ""

            # 3) Host starts playing Anime C, then metadata arrives and refreshes title on same media:
            # playback state must stay intact and no disruptive room reset is broadcast.
            await host_socket.incoming.put(
                json.dumps({"type": "state", "position": 42.0, "playing": True, "media": [15, 2, 0]})
            )
            await wait_for_message(guest_socket, "state")
            room_messages_before = len([m for m in guest_socket.sent if m.get("type") == "room"])
            refreshed = await service.move(
                room["id"], "host", bangumi_id=15, episode=2, file=0, title="Anime C · 第 2 集",
            )
            assert refreshed["room"]["title"] == "Anime C · 第 2 集"
            assert service._rooms[room["id"]].state is not None
            assert service._rooms[room["id"]].state["position"] == 42.0
            await asyncio.sleep(0.02)
            room_messages_after = len([m for m in guest_socket.sent if m.get("type") == "room"])
            assert room_messages_after == room_messages_before
        finally:
            host_task.cancel()
            guest_task.cancel()
            await asyncio.gather(host_task, guest_task, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("episode,file", [(1.0, 0), (2.5, 3)])
def test_kind_only_move_separates_host_state_and_sync_barriers(episode: float, file: int) -> None:
    from ab_monitor.domain.schemas import WatchRoomCreate, WatchRoomMove
    from pydantic import ValidationError

    async def scenario() -> None:
        service = WatchRoomService()
        host = {"id": "host", "username": "owner"}
        guest = {"id": "guest", "username": "viewer"}
        args = dict(bangumi_id=7, episode=episode, file=file)
        payload = WatchRoomCreate.model_validate({**args, "name": "same-number", "episode_kind": "sp"})
        room = await service.create(host, **payload.model_dump())
        assert room["episode_kind"] == "sp"
        with pytest.raises(ValidationError):
            WatchRoomMove.model_validate({**args, "episode_kind": "other"})
        with pytest.raises(PermissionError):
            await service.move(room["id"], "guest", **args)
        a, b = FakeWebSocket(), FakeWebSocket()
        tasks = [asyncio.create_task(service.connect(room["id"], user, socket))  # type: ignore[arg-type]
                 for user, socket in [(host, a), (guest, b)]]
        try:
            await wait_for_message(a, "room")
            assert (await wait_for_message(b, "room"))["room"]["episode_kind"] == "sp"
            media = [7, episode, file]
            await a.incoming.put(json.dumps({"type": "sync_hello", "version": 1}))
            await wait_for_message(a, "sync_supported")
            request = {"type": "sync_request", "action": "pause", "position": 17, "playback_rate": 1}
            for identity in ({}, {"media": media}, {"media": [*media, "sp"]}):
                await a.incoming.put(json.dumps({"type": "state", "position": len(identity.get("media", [])), **identity}))
                await a.incoming.put(json.dumps({**request, **identity}))
            assert (await wait_for_message(b, "state"))["position"] == 4
            assert (await wait_for_message(a, "room_sync"))["media"] == [*media, "sp"]
            move = WatchRoomMove.model_validate(args)
            tv = await service.move(room["id"], "host", **move.model_dump())
            assert "episode_kind" not in tv["room"]
            assert service._rooms[room["id"]].state is None
            assert service._rooms[room["id"]].media == tuple(media)
            back = await service.move(room["id"], "host", **args, episode_kind="sp")
            assert back["room"]["episode_kind"] == "sp"
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await service.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("host_disconnect", [True, False])
def test_asgi_cancellation_releases_members_and_cancels_socket_tasks(host_disconnect: bool) -> None:
    from anyio import CancelScope

    async def scenario() -> None:
        service = WatchRoomService()
        owner = {"id": "host", "username": "owner"}
        guest = {"id": "other", "username": "viewer"}
        room = await service.create(owner, name="Room", title="", bangumi_id=9, episode=1, file=0)
        socket = FakeWebSocket()
        active = service._rooms[room["id"]]
        try:
            with CancelScope() as connection:
                async def disconnect() -> None:
                    await wait_for_message(socket, "room")
                    assert len(active.clients) == 1
                    connection.cancel()

                cancel_task = asyncio.create_task(disconnect())
                await service.connect(room["id"], owner if host_disconnect else guest, socket)  # type: ignore[arg-type]
            await cancel_task
            assert active.clients == {}
            assert (active.host_disconnected_at is not None) == host_disconnect
            assert not any(task.get_name().startswith("watch-room-send-") for task in asyncio.all_tasks())
        finally:
            await service.shutdown()

    asyncio.run(scenario())
