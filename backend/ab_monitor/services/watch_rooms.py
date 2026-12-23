from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from anyio import CancelScope
from fastapi import WebSocket, WebSocketDisconnect

from .watch_room_sync import RoomMedia, RoomSync


@dataclass
class RoomClient:
    SEND_TIMEOUT_SECONDS = 3
    CONTROL_QUEUE_MAXSIZE = 32

    connection_id: str
    user_id: str
    username: str
    websocket: WebSocket
    connected_at: float = field(default_factory=time.time)
    message_window_at: float = field(default_factory=time.monotonic)
    message_count: int = 0
    last_state_at: float = 0.0
    coordinated: bool = False
    _control_outgoing: deque[dict[str, Any]] = field(default_factory=deque)
    _pending_state: dict[str, Any] | None = None
    _has_outbound: asyncio.Event = field(default_factory=asyncio.Event)
    writer: asyncio.Task[None] | None = None
    overflowed: bool = False
    finished: asyncio.Event = field(default_factory=asyncio.Event)

    def send(self, payload: dict[str, Any]) -> None:
        if not self.writer or self.writer.done() or self.overflowed:
            return
        if payload.get("type") == "state":
            # Latest-only coalescing for ephemeral playback heartbeats: a
            # temporarily slow guest never overflows the control queue or
            # receives bursts of stale positions after TCP backpressure clears.
            self._pending_state = payload
            self._has_outbound.set()
            return
        if payload.get("type") == "room":
            # A room welcome/move supersedes any unsent state from prior media.
            self._pending_state = None
        if len(self._control_outgoing) >= self.CONTROL_QUEUE_MAXSIZE:
            self.overflowed = True
            self._has_outbound.set()
            return
        self._control_outgoing.append(payload)
        self._has_outbound.set()

    async def write(self) -> None:
        # A socket has one ordered writer. Transport backpressure never
        # prevents other sockets from acknowledging the shared barrier.
        try:
            while not self.overflowed:
                while not self._control_outgoing and self._pending_state is None and not self.overflowed:
                    self._has_outbound.clear()
                    await self._has_outbound.wait()
                if self.overflowed:
                    break
                if self._control_outgoing:
                    payload = self._control_outgoing.popleft()
                else:
                    if self._pending_state is None:
                        continue
                    payload = self._pending_state
                    self._pending_state = None
                await asyncio.wait_for(self.websocket.send_json(payload), timeout=self.SEND_TIMEOUT_SECONDS)
        except (OSError, RuntimeError, TimeoutError, WebSocketDisconnect):
            pass
        try:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.websocket.close(code=1013), timeout=1)
        finally:
            self.finished.set()

    async def stop_writer(self) -> None:
        if self.writer:
            self.writer.cancel()
            await asyncio.gather(self.writer, return_exceptions=True)

    async def close(self, reason: str) -> None:
        try:
            await self.stop_writer()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.websocket.send_json({"type": "room_closed", "reason": reason}), timeout=1)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.websocket.close(code=1000), timeout=1)
        finally:
            self.finished.set()


@dataclass
class WatchRoom:
    id: str
    name: str
    title: str
    host_id: str
    host_username: str
    bangumi_id: int
    episode: float
    file: int
    created_at: float
    updated_at: float
    host_disconnected_at: float | None = None
    state: dict[str, Any] | None = None
    clients: dict[str, RoomClient] = field(default_factory=dict)
    sync: RoomSync = field(default_factory=RoomSync)
    episode_kind: str = "tv"

    @property
    def media(self) -> RoomMedia:
        if self.episode_kind == "sp":
            return self.bangumi_id, self.episode, self.file, "sp"
        return self.bangumi_id, self.episode, self.file


class WatchRoomError(ValueError):
    pass


class WatchRoomService:
    HOST_RECONNECT_SECONDS = 24 * 60.0
    IDLE_SECONDS = 6 * 60 * 60
    MAX_ROOMS = 50
    MAX_CONNECTIONS_PER_ROOM = 32

    def __init__(self) -> None:
        self._rooms: dict[str, WatchRoom] = {}
        self._host_expiry_tasks: dict[str, asyncio.Task[None]] = {}
        self._sync_tasks: dict[str, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _clean_text(value: Any, maximum: int) -> str:
        return "".join(character for character in str(value or "") if character >= " ").strip()[:maximum]

    @staticmethod
    def _member_count(room: WatchRoom) -> int:
        return len({client.user_id for client in room.clients.values()})

    @staticmethod
    def _host_connected(room: WatchRoom) -> bool:
        return any(client.user_id == room.host_id for client in room.clients.values())

    def _public_room(self, room: WatchRoom) -> dict[str, Any]:
        return {
            "id": room.id,
            "name": room.name,
            "title": room.title,
            "host_username": room.host_username,
            "bangumi_id": room.bangumi_id,
            "episode": room.episode,
            "file": room.file,
            **({"episode_kind": "sp"} if room.episode_kind == "sp" else {}),
            "members": self._member_count(room),
            "host_connected": self._host_connected(room),
            "created_at": room.created_at,
            "updated_at": room.updated_at,
        }

    def _expired(self, room: WatchRoom, now: float) -> bool:
        if now - room.updated_at > self.IDLE_SECONDS:
            return True
        return (
            room.host_disconnected_at is not None
            and now - room.host_disconnected_at >= self.HOST_RECONNECT_SECONDS
        )

    def _cancel_host_expiry_locked(self, room_id: str) -> None:
        task = self._host_expiry_tasks.pop(room_id, None)
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def _schedule_host_expiry_locked(self, room: WatchRoom, disconnected_at: float) -> None:
        self._cancel_host_expiry_locked(room.id)
        self._host_expiry_tasks[room.id] = asyncio.create_task(
            self._expire_disconnected_host(room.id, disconnected_at),
            name=f"watch-room-expiry-{room.id}",
        )

    async def _expire_disconnected_host(self, room_id: str, disconnected_at: float) -> None:
        expired_room: WatchRoom | None = None
        current_task = asyncio.current_task()
        deadline = disconnected_at + self.HOST_RECONNECT_SECONDS
        try:
            while True:
                await asyncio.sleep(max(0.0, deadline - time.time()))
                async with self._lock:
                    room = self._rooms.get(room_id)
                    if (
                        not room
                        or room.host_disconnected_at != disconnected_at
                        or self._host_connected(room)
                    ):
                        break
                    if time.time() < deadline:
                        continue
                    self._cancel_sync_locked(room_id)
                    expired_room = self._rooms.pop(room_id)
                    break
        finally:
            async with self._lock:
                if self._host_expiry_tasks.get(room_id) is current_task:
                    self._host_expiry_tasks.pop(room_id, None)
        if expired_room:
            await self._notify_closed([expired_room], "\u623f\u4e3b\u79bb\u5f00\u5df2\u8d85\u8fc7 24 \u5206\u949f")

    def _remove_expired_locked(self) -> list[WatchRoom]:
        now = time.time()
        expired = [room for room in self._rooms.values() if self._expired(room, now)]
        for room in expired:
            self._rooms.pop(room.id, None)
            self._cancel_host_expiry_locked(room.id)
            self._cancel_sync_locked(room.id)
        return expired

    async def _notify_closed(self, rooms: list[WatchRoom], reason: str) -> None:
        for room in rooms:
            await asyncio.gather(*(client.close(reason) for client in list(room.clients.values())))

    async def create(
        self,
        user: dict[str, Any],
        *,
        name: str,
        title: str,
        bangumi_id: int,
        episode: float,
        file: int,
        episode_kind: str = "tv",
    ) -> dict[str, Any]:
        if episode_kind not in ("tv", "sp"):
            raise WatchRoomError("Invalid episode kind")
        room_name = self._clean_text(name, 40)
        if not room_name:
            raise WatchRoomError("\u8bf7\u8f93\u5165\u623f\u95f4\u540d")
        user_id = str(user.get("id") or "")
        username = self._clean_text(user.get("username"), 80)
        if not user_id or not username:
            raise WatchRoomError("\u8d26\u6237\u4fe1\u606f\u65e0\u6548")

        async with self._lock:
            expired = self._remove_expired_locked()
            replaced = [room for room in self._rooms.values() if room.host_id == user_id]
            # 容量上限先于销毁判定(扣除本房间主即将替换的自有房间):
            # 旧实现先销毁旧房间再查上限, 满房报错路径旧房间已从表里消失,
            # 成员收不到 room_closed 也不会被断开, 只能挂到 TCP 断开为止。
            full = len(self._rooms) - len(replaced) >= self.MAX_ROOMS
            room: WatchRoom | None = None
            if not full:
                for room in replaced:
                    self._rooms.pop(room.id, None)
                    self._cancel_host_expiry_locked(room.id)
                    self._cancel_sync_locked(room.id)
                now = time.time()
                room = WatchRoom(
                    id=secrets.token_urlsafe(8),
                    name=room_name,
                    title=self._clean_text(title, 160),
                    host_id=user_id,
                    host_username=username,
                    bangumi_id=bangumi_id,
                    episode=episode,
                    file=file,
                    episode_kind=episode_kind,
                    created_at=now,
                    updated_at=now,
                )
                self._rooms[room.id] = room

        await self._notify_closed(expired, "\u623f\u95f4\u5df2\u8fc7\u671f")
        if full or room is None:
            raise WatchRoomError(
                "\u5f53\u524d\u623f\u95f4\u6570\u91cf\u5df2\u8fbe\u4e0a\u9650\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5"
            )
        await self._notify_closed(replaced, "\u623f\u4e3b\u521b\u5efa\u4e86\u65b0\u623f\u95f4")
        return self._public_room(room)

    async def list_rooms(self) -> list[dict[str, Any]]:
        async with self._lock:
            expired = self._remove_expired_locked()
            rooms = sorted(self._rooms.values(), key=lambda room: room.updated_at, reverse=True)
            payload = [self._public_room(room) for room in rooms]
        await self._notify_closed(expired, "\u623f\u95f4\u5df2\u8fc7\u671f")
        return payload

    async def room(self, room_id: str) -> dict[str, Any]:
        async with self._lock:
            expired = self._remove_expired_locked()
            room = self._rooms.get(room_id)
            payload = self._public_room(room) if room else None
        await self._notify_closed(expired, "\u623f\u95f4\u5df2\u8fc7\u671f")
        if payload is None:
            raise WatchRoomError("\u623f\u95f4\u4e0d\u5b58\u5728\u6216\u5df2\u7ed3\u675f")
        return payload

    async def close(self, room_id: str, user_id: str) -> None:
        async with self._lock:
            room = self._rooms.get(room_id)
            if not room:
                return
            if room.host_id != user_id:
                raise PermissionError("\u53ea\u6709\u623f\u4e3b\u53ef\u4ee5\u7ed3\u675f\u623f\u95f4")
            self._rooms.pop(room_id, None)
            self._cancel_host_expiry_locked(room_id)
            self._cancel_sync_locked(room_id)
        await self._notify_closed([room], "\u623f\u4e3b\u5df2\u7ed3\u675f\u623f\u95f4")

    async def move(
        self,
        room_id: str,
        user_id: str,
        *,
        bangumi_id: int,
        episode: float,
        file: int,
        title: str | None = None,
        episode_kind: str = "tv",
    ) -> dict[str, Any]:
        """Adopt the room to the host's current anime/episode and notify members.

        Without this the host could never change anime or episodes: every
        reconnecting host received the stale room payload and was navigated back
        to the media the room was created with.
        """
        try:
            new_bangumi = int(bangumi_id)
            new_episode = min(float(episode), 100_000.0)
            new_file = max(0, min(100, int(file)))
        except (TypeError, ValueError) as exc:
            raise WatchRoomError("\u5267\u96c6\u4fe1\u606f\u65e0\u6548") from exc
        if new_bangumi <= 0 or not 0 <= new_episode <= 100_000 or episode_kind not in ("tv", "sp"):
            raise WatchRoomError("\u5267\u96c6\u4fe1\u606f\u65e0\u6548")
        cleaned_title = self._clean_text(title, 160) if title is not None else ""
        async with self._lock:
            room = self._rooms.get(room_id)
            if not room:
                raise WatchRoomError("\u623f\u95f4\u4e0d\u5b58\u5728\u6216\u5df2\u7ed3\u675f")
            if room.host_id != user_id:
                raise PermissionError("\u53ea\u6709\u623f\u4e3b\u53ef\u4ee5\u5207\u6362\u623f\u95f4\u64ad\u653e\u7684\u5267\u96c6")
            same_media = (
                int(room.bangumi_id) == new_bangumi
                and float(room.episode) == new_episode
                and int(room.file) == new_file
                and room.episode_kind == episode_kind
            )
            if not same_media:
                room.bangumi_id = new_bangumi
                room.episode = new_episode
                room.file = new_file
                room.episode_kind = episode_kind
                # The title can contain an episode, edition or source label.
                # Until metadata arrives, only the room name is media-independent.
                room.title = cleaned_title
                # The stored playback position belongs to the previous episode.
                room.state = None
                room.updated_at = time.time()
                room.sync.switch_media({
                    f"guest:{peer.user_id}" for peer in room.clients.values()
                    if peer.coordinated and peer.user_id != room.host_id
                }, room.updated_at)
                self._cancel_sync_locked(room_id)
            elif cleaned_title and cleaned_title != room.title:
                # Non-disruptive title refresh (e.g. metadata loaded after move):
                # keep active playback state and barrier intact.
                room.title = cleaned_title
            public_room = self._public_room(room)
        if same_media:
            return {"ok": True, "room": public_room}
        self._broadcast(
            room,
            {"type": "room", "role": "guest", "room": public_room, "state": None},
        )
        return {"ok": True, "room": public_room}

    def _broadcast(
        self,
        room: WatchRoom,
        payload: dict[str, Any],
        *,
        exclude: str | None = None,
    ) -> None:
        for connection_id, client in room.clients.items():
            if connection_id == exclude or (payload.get("type") == "room_sync" and not client.coordinated):
                continue
            if payload.get("type") == "room":
                client.send({**payload, "role": "host" if client.user_id == room.host_id else "guest"})
            else:
                client.send(payload)

    def _cancel_sync_locked(self, room_id: str) -> None:
        task = self._sync_tasks.pop(room_id, None)
        if task and task is not asyncio.current_task():
            task.cancel()

    async def _expire_sync(self, room: WatchRoom, revision: int) -> None:
        delay = room.sync.WAIT_SECONDS
        while True:
            await asyncio.sleep(delay)
            async with self._lock:
                if self._rooms.get(room.id) is not room or self._sync_tasks.get(room.id) is not asyncio.current_task():
                    return
                now = time.time()
                message = room.sync.expire(revision, now)
                barrier = room.sync.barrier
                if message:
                    self._broadcast(room, message)
                if barrier is None or barrier.revision != revision:
                    self._sync_tasks.pop(room.id)
                    return
                next_deadline = barrier.deadline if now < barrier.deadline else barrier.host_deadline
                delay = max(0.001, next_deadline - now)

    async def _handle_sync(self, room: WatchRoom, client: RoomClient, payload: dict[str, Any]) -> None:
        kind = payload.get("type")
        if kind == "sync_ping":
            if client.coordinated and type(payload.get("nonce")) is int:
                client.send({"type": "sync_pong", "nonce": payload["nonce"], "server_time": time.time()})
            return
        message = None
        async with self._lock:
            if self._rooms.get(room.id) is not room:
                return
            now = time.time()
            if kind == "sync_hello":
                if type(payload.get("version")) is not int or payload["version"] != 1:
                    return
                client.coordinated = True
                state_time = room.state["server_time"] if room.state else None
                message = {
                    "type": "sync_supported", "version": 1, "server_time": now,
                    "snapshot": room.sync.snapshot(now, state_time),
                }
            elif client.coordinated and kind == "sync_request" and client.user_id == room.host_id:
                message = room.sync.begin(
                    payload, room.media, client.connection_id,
                    {client.connection_id} | {
                        f"guest:{peer.user_id}" for peer in room.clients.values()
                        if peer.coordinated and peer.user_id != room.host_id
                    }, now,
                )
                if message:
                    self._cancel_sync_locked(room.id)
                    room.updated_at = now
                    if message["phase"] == "prepare":
                        self._sync_tasks[room.id] = asyncio.create_task(
                            self._expire_sync(room, room.sync.revision), name=f"watch-room-sync-{room.id}",
                        )
            elif client.coordinated and kind == "sync_ready":
                peer = client.connection_id if client.user_id == room.host_id else f"guest:{client.user_id}"
                message = room.sync.acknowledge(payload.get("revision"), peer, now)
                if message:
                    self._cancel_sync_locked(room.id)
        if message:
            if kind == "sync_hello":
                client.send(message)
            else:
                self._broadcast(room, message)

    @staticmethod
    def _validated_state(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            position = max(0.0, min(24 * 60 * 60.0, float(payload.get("position") or 0)))
            duration = max(0.0, min(24 * 60 * 60.0, float(payload.get("duration") or 0)))
            playback_rate = max(0.25, min(4.0, float(payload.get("playback_rate") or 1)))
        except (TypeError, ValueError) as exc:
            raise WatchRoomError("\u64ad\u653e\u72b6\u6001\u683c\u5f0f\u65e0\u6548") from exc
        return {
            "type": "state",
            "position": position,
            "duration": duration,
            "playing": bool(payload.get("playing")),
            "buffering": bool(payload.get("buffering")),
            "playback_rate": playback_rate,
            "server_time": time.time(),
        }

    async def connect(self, room_id: str, user: dict[str, Any], websocket: WebSocket) -> None:
        user_id = str(user.get("id") or "")
        username = self._clean_text(user.get("username"), 80)
        connection_id = secrets.token_urlsafe(8)
        async with self._lock:
            room = self._rooms.get(room_id)
            if not room or self._expired(room, time.time()):
                raise WatchRoomError("\u623f\u95f4\u4e0d\u5b58\u5728\u6216\u5df2\u7ed3\u675f")
            if len(room.clients) >= self.MAX_CONNECTIONS_PER_ROOM:
                raise WatchRoomError("\u623f\u95f4\u4eba\u6570\u5df2\u6ee1")
            client = RoomClient(connection_id, user_id, username, websocket)
            room.clients[connection_id] = client
            if user_id == room.host_id:
                room.host_disconnected_at = None
                self._cancel_host_expiry_locked(room.id)
            room.updated_at = time.time()
            role = "host" if user_id == room.host_id else "guest"
            public_room = self._public_room(room)
            current_state = dict(room.state) if room.state else None

            client.writer = asyncio.create_task(client.write(), name=f"watch-room-send-{connection_id}")
            client.send({"type": "room", "role": role, "room": public_room, "state": current_state})

        try:
            self._broadcast(room, {"type": "members", "members": self._member_count(room)})
            reader = asyncio.create_task(self._read_client(room, client, role))
            finished = asyncio.create_task(client.finished.wait())
            try:
                completed, _ = await asyncio.wait((reader, finished), return_when=asyncio.FIRST_COMPLETED)
                if reader in completed:
                    reader.result()
            finally:
                reader.cancel()
                finished.cancel()
                with CancelScope(shield=True):
                    await asyncio.gather(reader, finished, return_exceptions=True)
        finally:
            # ASGI may cancel the entire connection scope during disconnect.
            # Drain only owned tasks and release the slot before propagating it.
            with CancelScope(shield=True):
                await client.stop_writer()
                await self._detach(room, client)

    async def _detach(self, room: WatchRoom, client: RoomClient) -> None:
        room_id, user_id, connection_id = room.id, client.user_id, client.connection_id
        async with self._lock:
            room.clients.pop(connection_id, None)
            room_is_active = self._rooms.get(room_id) is room
            frozen_state = None
            if room_is_active and user_id == room.host_id and not self._host_connected(room):
                disconnected_at = time.time()
                room.host_disconnected_at = disconnected_at
                self._schedule_host_expiry_locked(room, disconnected_at)
                if room.state and (room.state["playing"] or room.state["buffering"]):
                    frozen_state = {**room.state, "playing": False, "buffering": False, "server_time": disconnected_at}
                    room.state = frozen_state
            sync_message = None
            if room_is_active:
                if user_id == room.host_id:
                    sync_message = room.sync.disconnect(connection_id, time.time())
                elif not any(peer.coordinated and peer.user_id == user_id for peer in room.clients.values()):
                    sync_message = room.sync.disconnect(f"guest:{user_id}", time.time())
            if sync_message:
                self._cancel_sync_locked(room_id)
            members = self._member_count(room)
        if room_is_active:
            if sync_message:
                self._broadcast(room, sync_message)
            if frozen_state:
                self._broadcast(room, frozen_state)
            self._broadcast(room, {"type": "members", "members": members})

    async def _read_client(self, room: WatchRoom, client: RoomClient, role: str) -> None:
        while True:
            raw = await client.websocket.receive_text()
            if len(raw) > 4096:
                raise WatchRoomError("\u623f\u95f4\u6d88\u606f\u8fc7\u5927")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise WatchRoomError("\u623f\u95f4\u6d88\u606f\u683c\u5f0f\u65e0\u6548") from exc
            if not isinstance(payload, dict):
                continue
            now = time.monotonic()
            if now - client.message_window_at >= 1:
                client.message_window_at = now
                client.message_count = 0
            client.message_count += 1
            if client.message_count > 40:
                raise WatchRoomError("\u623f\u95f4\u6d88\u606f\u8fc7\u4e8e\u9891\u7e41")
            if payload.get("type") == "ping":
                client.send({"type": "pong", "server_time": time.time()})
                continue
            if payload.get("type") in ("sync_hello", "sync_ping", "sync_request", "sync_ready"):
                await self._handle_sync(room, client, payload)
                continue
            if role != "host" or payload.get("type") != "state":
                continue
            if now - client.last_state_at < 0.04:
                continue
            async with self._lock:
                active_room = self._rooms.get(room.id)
                if active_room is not room:
                    break
                if ("media" in payload or room.episode_kind == "sp") and payload.get("media") != list(room.media):
                    continue
                state = self._validated_state(payload)
                client.last_state_at = now
                room.state = state
                room.updated_at = state["server_time"]
            self._broadcast(room, state, exclude=client.connection_id)

    async def shutdown(self) -> None:
        async with self._lock:
            rooms = list(self._rooms.values())
            self._rooms.clear()
            expiry_tasks = [*self._host_expiry_tasks.values(), *self._sync_tasks.values()]
            self._host_expiry_tasks.clear()
            self._sync_tasks.clear()
            for task in expiry_tasks:
                task.cancel()
        if expiry_tasks:
            await asyncio.gather(*expiry_tasks, return_exceptions=True)
        await self._notify_closed(rooms, "\u670d\u52a1\u6b63\u5728\u91cd\u542f")
