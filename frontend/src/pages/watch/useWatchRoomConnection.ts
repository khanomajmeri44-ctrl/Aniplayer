import { roomMatches, roomMedia } from "../../lib/watchRoomMedia";
import { useEffect, useRef, type RefObject } from "react";
import type { WatchRoom, WatchRoomState } from "../../types";
import type { RoomSyncTransport, WatchRoomSync } from "../../lib/watchRoomSync";
import { tNow } from "../../i18n";

type Role = "host" | "guest";
const HEARTBEAT_MS = 4_000;
const RESPONSE_TIMEOUT_MS = 14_000;
type Ports = {
  role(): Role | null;
  hostState?(): Omit<WatchRoomState, "type" | "server_time"> | null;
  joined(room: WatchRoom, role: Role): void;
  moveHost(room: WatchRoom): Promise<unknown>;
  followMedia(room: WatchRoom): void;
  followState(state: WatchRoomState, force?: boolean): void;
  members(count: number): void;
  status(message: string): void;
  closed(reason: string): void;
  failed(reason: string): void;
  supported(value: boolean): void;
  record(event: string, role?: Role): void;
};

/** Owns the room socket, stale-connection fencing, negotiation and reconnect. */
export function useWatchRoomConnection(
  roomId: string, bangumiId: number, episode: number, file: number,
  socketRef: RefObject<WebSocket | null>, coordinator: WatchRoomSync, ports: Ports, episodeKind: "tv" | "sp" = "tv",
) {
  const latest = useRef(ports);
  useEffect(() => { latest.current = ports; });
  useEffect(() => {
    if (!roomId) return;
    const media = roomMedia(bangumiId, episode, file, episodeKind);
    let disposed = false;
    let reconnectTimer: number | null = null;
    let statusTimer: number | null = null;
    let activeSocket: WebSocket | null = null;
    let activeTransport: RoomSyncTransport | null = null;
    let retireActive: (() => void) | null = null;
    let reconnectAttempt = 0;
    let lastResponse = 0;
    let nextHeartbeat = 0;
    let matchingMedia = false;

    const clearReconnect = () => {
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    };
    const clearStatus = () => {
      if (statusTimer !== null) window.clearTimeout(statusTimer);
      statusTimer = null;
    };
    const showStatus = (message: string, delay: number) => {
      clearStatus();
      statusTimer = window.setTimeout(() => {
        if (!disposed) latest.current.status(message);
      }, delay);
    };
    const isCurrent = (socket: WebSocket) => !disposed && activeSocket === socket && socketRef.current === socket;
    const relayState = (state: WatchRoomState, force?: boolean) => {
      if (coordinator.holding) return;
      const now = Date.now() / 1000;
      const serverNow = coordinator.serverNow();
      const delay = serverNow !== null && Number.isFinite(state.server_time)
        ? Math.max(0, Math.min(2, serverNow - state.server_time)) : 0;
      latest.current.followState({ ...state, server_time: now - delay }, force);
    };

    const connect = () => {
      if (disposed || !navigator.onLine) return;
      clearReconnect();
      const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
      const socket = new WebSocket(`${protocol}//${window.location.host}/api/v1/watch-rooms/${encodeURIComponent(roomId)}/ws`);
      const transport: RoomSyncTransport = { send: payload => {
        if (!isCurrent(socket) || socket.readyState !== 1) return false;
        try {
          socket.send(JSON.stringify(payload));
          return true;
        } catch {
          return false;
        }
      } };
      activeSocket = socket;
      activeTransport = transport;
      socketRef.current = socket;
      matchingMedia = false;
      lastResponse = performance.now();
      nextHeartbeat = lastResponse + HEARTBEAT_MS;
      let serverError = "";
      // During the initial handshake a host may have navigated ahead of the
      // room. Once accepted, later room frames are server-confirmed moves.
      let negotiated = false;
      const retire = () => {
        if (!isCurrent(socket)) return;
        const p = latest.current;
        p.record("room_ws_close");
        coordinator.disconnect(transport);
        p.supported(false);
        activeTransport = null;
        retireActive = null;
        activeSocket = null;
        socketRef.current = null;
        socket.close();
        const delay = Math.min(3_000, 350 * (2 ** reconnectAttempt));
        reconnectAttempt += 1;
        showStatus(tNow("watch.roomConnection.reconnecting"), p.role() === "host" ? 2_500 : 900);
        reconnectTimer = window.setTimeout(connect, delay);
      };
      retireActive = retire;
      showStatus(tNow("watch.roomConnection.connecting"), latest.current.role() === "host" ? 2_500 : 500);
      socket.onopen = () => { if (isCurrent(socket)) latest.current.record("room_ws_open"); };
      socket.onmessage = event => {
        if (!isCurrent(socket)) return;
        let message: Record<string, unknown>;
        try {
          const value: unknown = JSON.parse(String(event.data || "{}"));
          if (!value || typeof value !== "object") return;
          message = value as Record<string, unknown>;
        } catch { return; }

        const p = latest.current;
        // Any valid server frame proves the WebSocket transport is alive; do
        // not retire an active room session if a pong queues behind state traffic.
        lastResponse = performance.now();
        if (message.type === "pong") {
          return;
        } else if (message.type === "sync_supported" || message.type === "sync_pong" || message.type === "room_sync") {
          coordinator.receive(message);
          if (message.type === "sync_supported") p.supported(coordinator.supported);
        } else if (message.type === "room") {
          const room = message.room as WatchRoom;
          if (!room?.id) return;
          const role = message.role === "host" ? "host" : "guest";
          matchingMedia = false;
          p.record("room_join", role);
          clearStatus();
          p.joined(room, role);
          if (!roomMatches(room, bangumiId, episode, file, episodeKind)) {
            coordinator.disconnect(transport);
            p.supported(false);
            if (role === "host" && !negotiated) {
              // Reconcile from the authoritative room again after a failed move.
              void p.moveHost(room).catch(() => { if (!matchingMedia) retire(); });
            } else {
              p.followMedia(room);
            }
            return;
          }
          reconnectAttempt = 0;
          matchingMedia = true;
          negotiated = true;
          coordinator.connect(room.id, media, transport);
          if (role === "guest" && message.state) relayState(message.state as WatchRoomState, true);
        } else if (message.type === "members") {
          p.members(Number(message.members || 0));
        } else if (message.type === "state" && matchingMedia && p.role() === "guest") {
          relayState(message as unknown as WatchRoomState);
        } else if (message.type === "room_closed") {
          disposed = true;
          coordinator.disconnect(transport);
          p.closed(typeof message.reason === "string" ? message.reason : tNow("watch.roomConnection.ended"));
        } else if (message.type === "error") {
          serverError = typeof message.message === "string" ? message.message : tNow("watch.roomConnection.failed");
          p.failed(serverError);
        }
      };
      socket.onclose = event => {
        if (!isCurrent(socket)) return;
        if (event?.code === 1008) {
          disposed = true;
          clearStatus();
          coordinator.disconnect(transport);
          latest.current.closed(event.reason || serverError || tNow("watch.roomConnection.failed"));
        } else {
          retire();
        }
      };
      socket.onerror = retire;
    };

    const offline = () => { clearReconnect(); retireActive?.(); };
    const online = () => { if (!activeSocket) connect(); };
    const sampleClock = window.setInterval(() => {
      const now = performance.now();
      const socket = activeSocket;
      if (!socket || disposed) return;
      if (now - lastResponse >= RESPONSE_TIMEOUT_MS) {
        // Retire before waiting on the browser's close handshake, which can
        // outlive a network change or a vanished TCP peer.
        retireActive?.();
        return;
      }
      if (socket.readyState === WebSocket.OPEN && now >= nextHeartbeat) {
        activeTransport?.send({ type: "ping" });
        nextHeartbeat = now + HEARTBEAT_MS;
      }
      coordinator.sampleClock();
    }, 2_000);
    const reportHost = window.setInterval(() => {
      if (disposed || !matchingMedia || latest.current.role() !== "host") return;
      const state = latest.current.hostState?.();
      if (state) activeTransport?.send({ type: "state", ...state, media });
    }, 400);
    window.addEventListener("offline", offline);
    window.addEventListener("online", online);
    connect();
    return () => {
      disposed = true;
      window.removeEventListener("offline", offline);
      window.removeEventListener("online", online);
      window.clearInterval(sampleClock);
      window.clearInterval(reportHost);
      if (activeTransport) coordinator.disconnect(activeTransport);
      clearReconnect();
      clearStatus();
      const socket = activeSocket;
      if (socket && socketRef.current === socket) socketRef.current = null;
      if (socket) {
        socket.onmessage = null;
        socket.onclose = null;
        socket.onerror = null;
        socket.close();
      }
    };
  }, [bangumiId, coordinator, episode, episodeKind, file, roomId, socketRef]);
}
