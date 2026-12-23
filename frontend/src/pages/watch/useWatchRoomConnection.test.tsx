// @vitest-environment happy-dom

import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { WatchRoomSync } from "../../lib/watchRoomSync";
import { useWatchRoomConnection } from "./useWatchRoomConnection";

class RoomSocket {
  static CLOSING = 2;
  static OPEN = 1;
  static instances: RoomSocket[] = [];
  readyState = RoomSocket.OPEN;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  onerror: (() => void) | null = null;
  sent: Array<{ type: string }> = [];

  constructor() { RoomSocket.instances.push(this); }
  send(text: string) { this.sent.push(JSON.parse(text)); }
  // A half-open transport can remain stuck in CLOSING.
  close() { this.readyState = RoomSocket.CLOSING; }
  receive(message: object) { this.onmessage?.({ data: JSON.stringify(message) }); }
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  RoomSocket.instances.length = 0;
});

it("rejoins a silent room socket even when the old socket never emits close", async () => {
  vi.stubGlobal("WebSocket", RoomSocket);
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);

  vi.useFakeTimers({ toFake: ["performance", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  const root = createRoot(document.createElement("div"));
  const socketRef = { current: null };
  const coordinator = new WatchRoomSync();
  const joined = vi.fn();
  const followState = vi.fn();
  function Connection() {
    useWatchRoomConnection("fixture", 7, 3, 0, socketRef, coordinator, {
      role: () => "guest", joined, followState,
      moveHost: () => Promise.resolve(), followMedia: vi.fn(), members: vi.fn(), status: vi.fn(),
      closed: vi.fn(), failed: vi.fn(), supported: vi.fn(), record: vi.fn(),
    });
    return null;
  }
  const welcome = { type: "room", role: "guest", room: { id: "fixture", bangumi_id: 7, episode: 3, file: 0 } };
  try {
    act(() => { root.render(<Connection />); });
    const first = RoomSocket.instances[0];
    first.receive(welcome);
    await vi.advanceTimersByTimeAsync(4_000);
    expect(first.sent).toContainEqual({ type: "ping" });
    first.receive({ type: "pong" });
    await vi.advanceTimersByTimeAsync(12_000);
    expect(RoomSocket.instances).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(first.readyState).toBe(RoomSocket.CLOSING);
    expect(RoomSocket.instances).toHaveLength(2);
    const second = RoomSocket.instances[1];
    second.receive({ ...welcome, state: { position: 82, playing: true } });
    first.receive({ type: "state", position: 37, playing: false });
    expect(joined).toHaveBeenCalledTimes(2);
    expect(followState).toHaveBeenCalledOnce();
    expect(followState).toHaveBeenCalledWith(expect.objectContaining({ position: 82, playing: true }), true);
  } finally {
    act(() => { root.unmount(); });
  }
});

it("retries a failed host episode move and publishes only after the room matches", async () => {
  vi.stubGlobal("WebSocket", RoomSocket);
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.useFakeTimers({ toFake: ["performance", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  const root = createRoot(document.createElement("div"));
  const socketRef = { current: null };
  const coordinator = new WatchRoomSync();
  const moveHost = vi.fn()
    .mockRejectedValueOnce(new Error("transient move failure"))
    .mockResolvedValue(undefined);
  function Connection() {
    useWatchRoomConnection("fixture", 7, 3, 0, socketRef, coordinator, {
      role: () => "host", joined: vi.fn(), followState: vi.fn(),
      hostState: () => ({ position: 2, duration: 90, playing: true, buffering: false, playback_rate: 1 }),
      moveHost, followMedia: vi.fn(), members: vi.fn(), status: vi.fn(),
      closed: vi.fn(), failed: vi.fn(), supported: vi.fn(), record: vi.fn(),
    });
    return null;
  }
  const previousMedia = { type: "room", role: "host", room: { id: "fixture", bangumi_id: 7, episode: 2, file: 0 } };
  try {
    act(() => { root.render(<Connection />); });
    const first = RoomSocket.instances[0];
    first.receive(previousMedia);
    await vi.advanceTimersByTimeAsync(400);
    expect(RoomSocket.instances).toHaveLength(2);
    expect(first.sent.some(message => message.type === "state")).toBe(false);
    const second = RoomSocket.instances[1];
    second.receive(previousMedia);
    await vi.advanceTimersByTimeAsync(400);
    expect(moveHost).toHaveBeenCalledTimes(2);
    expect(second.sent.some(message => message.type === "state")).toBe(false);
    second.receive({ ...previousMedia, room: { ...previousMedia.room, episode: 3 } });
    await vi.advanceTimersByTimeAsync(400);
    expect(second.sent).toContainEqual(expect.objectContaining({ type: "state", position: 2, media: [7, 3, 0] }));
  } finally {
    act(() => { root.unmount(); });
  }
});

it("keeps an actively streaming guest socket alive past 14s when state frames arrive without pong", async () => {
  vi.stubGlobal("WebSocket", RoomSocket);
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.useFakeTimers({ toFake: ["performance", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  const root = createRoot(document.createElement("div"));
  const socketRef = { current: null };
  const coordinator = new WatchRoomSync();
  const followState = vi.fn();
  function Connection() {
    useWatchRoomConnection("fixture", 7, 3, 0, socketRef, coordinator, {
      role: () => "guest", joined: vi.fn(), followState,
      moveHost: () => Promise.resolve(), followMedia: vi.fn(), members: vi.fn(), status: vi.fn(),
      closed: vi.fn(), failed: vi.fn(), supported: vi.fn(), record: vi.fn(),
    });
    return null;
  }
  const welcome = { type: "room", role: "guest", room: { id: "fixture", bangumi_id: 7, episode: 3, file: 0 } };
  try {
    act(() => { root.render(<Connection />); });
    const first = RoomSocket.instances[0];
    first.receive(welcome);
    for (let step = 1; step <= 10; step += 1) {
      await vi.advanceTimersByTimeAsync(2_000);
      first.receive({ type: "state", position: step * 2, playing: true });
    }
    expect(RoomSocket.instances).toHaveLength(1);
    expect(followState).toHaveBeenCalledTimes(10);
  } finally {
    act(() => { root.unmount(); });
  }
});

it.each(["host", "guest"] as const)("fences %s when TV and SP share all three legacy identifiers", async role => {
  vi.stubGlobal("WebSocket", RoomSocket);
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.useFakeTimers({ toFake: ["performance", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  const root = createRoot(document.createElement("div"));
  const socketRef = { current: null };
  const coordinator = new WatchRoomSync();
  const moveHost = vi.fn().mockResolvedValue(undefined);
  const followMedia = vi.fn();
  const followState = vi.fn();
  function Connection() {
    useWatchRoomConnection("fixture", 7, 3, 0, socketRef, coordinator, {
      role: () => role, joined: vi.fn(), followState, followMedia,
      hostState: () => ({ position: 12, duration: 90, playing: true, buffering: false, playback_rate: 1 }),
      moveHost, members: vi.fn(), status: vi.fn(), closed: vi.fn(),
      failed: vi.fn(), supported: vi.fn(), record: vi.fn(),
    }, "sp");
    return null;
  }
  const prior = { id: "fixture", bangumi_id: 7, episode: 3, file: 0 };
  try {
    act(() => { root.render(<Connection />); });
    const socket = RoomSocket.instances[0];
    socket.receive({ type: "room", role, room: prior, state: { position: 50 } });
    socket.receive({ type: "state", position: 64 });
    await vi.advanceTimersByTimeAsync(600);
    expect(role === "host" ? moveHost : followMedia).toHaveBeenCalledWith(prior);
    expect(followState).not.toHaveBeenCalled();
    expect(socket.sent.some(message => message.type === "state")).toBe(false);
    socket.receive({ type: "room", role, room: { ...prior, episode_kind: "sp" }, state: { position: 12 } });
    await vi.advanceTimersByTimeAsync(600);
    if (role === "host") {
      expect(socket.sent).toContainEqual(expect.objectContaining({ type: "state", media: [7, 3, 0, "sp"] }));
    } else {
      expect(followState).toHaveBeenCalledWith(expect.objectContaining({ position: 12 }), true);
    }
    // After a successful handshake, a room event is an authoritative switch.
    // The previous player must not undo a switch while the destination route is mounting.
    moveHost.mockClear();
    followMedia.mockClear();
    for (const next of [prior, { ...prior, bangumi_id: 9, episode: 2, file: 3 }]) {
      socket.receive({ type: "room", role, room: next, state: null });
      expect(followMedia).toHaveBeenLastCalledWith(next);
    }
    expect(moveHost).not.toHaveBeenCalled();
    socket.sent.length = 0;
    await vi.advanceTimersByTimeAsync(600);
    expect(socket.sent.some(message => message.type === "state")).toBe(false);
  } finally {
    act(() => { root.unmount(); });
  }
});
