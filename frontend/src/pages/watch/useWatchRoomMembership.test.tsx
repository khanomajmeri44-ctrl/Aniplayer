// @vitest-environment happy-dom
import { act, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { endpoints } from "../../lib/api";
import type { WatchRoom } from "../../lib/watchRoomMedia";
import { WatchRoomSync } from "../../lib/watchRoomSync";
import { useWatchRoomMembership } from "./useWatchRoomMembership";

vi.mock("./useWatchRoomConnection", () => ({ useWatchRoomConnection: vi.fn() }));

const room: WatchRoom = {
  id: "test", title: "Season", name: "Test Room", bangumi_id: 7, episode: 1, file: 0, episode_kind: "sp",
  host_username: "tester", members: 1, host_connected: true, created_at: 1, updated_at: 1,
};

beforeEach(() => { vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true); });
afterEach(() => {
  window.history.replaceState(null, "", "/");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function mount(role: null | "guest" | "host" = null) {
  const root = createRoot(document.createElement("div"));
  const setRoomId = vi.fn();
  const resetPlayback = vi.fn();
  const coordinator = new WatchRoomSync();
  let state!: ReturnType<typeof useWatchRoomMembership>;
  function Harness({ episode }: { episode: number }) {
    const current = useWatchRoomMembership({
      roomId: role ? room.id : "", roomRole: role, roomRoleRef: { current: role }, roomCoordinator: coordinator,
      startupIdentity: "7:sp:" + episode, bangumiId: 7, episode, file: 0, episodeKind: "sp",
      setRoomId, setRoomRole: vi.fn(), setRoomWaiting: vi.fn(), setCoordinatedMedia: vi.fn(),
      resetPlayback, onGuest: vi.fn(), hostState: () => null, followState: vi.fn(),
    });
    useEffect(() => { state = current; });
    return null;
  }
  const render = (episode: number) => act(() => {
    root.render(<MemoryRouter><Harness episode={episode} /></MemoryRouter>);
  });
  render(1);
  act(() => { state.setRoomName("  together "); });
  return { render, setRoomId, resetPlayback, read: () => state, close: () => act(() => root.unmount()) };
}

it("aborts a retired room request and ignores a late success even when the original route returns", async () => {
  let resolve!: (value: { ok: boolean; room: WatchRoom }) => void;
  const request = new Promise<{ ok: boolean; room: WatchRoom }>(done => { resolve = done; });
  const create = vi.spyOn(endpoints, "createWatchRoom").mockReturnValue(request);
  const app = mount();
  try {
    let first!: Promise<void>;
    act(() => { first = app.read().createRoom(); void app.read().createRoom(); });
    expect(create).toHaveBeenCalledTimes(1);
    expect(create.mock.calls[0][0]).toMatchObject({ name: "together", episode_kind: "sp", episode: 1 });
    expect(app.read().roomBusy).toBe(true);
    app.render(2);
    expect(create.mock.calls[0][1]?.aborted).toBe(true);
    app.render(1);
    expect(app.read().roomBusy).toBe(false);
    await act(async () => { resolve({ ok: true, room }); await first; });
    expect(app.setRoomId).not.toHaveBeenCalled();
    expect(window.location.search).not.toContain("room=");
    expect(app.read().roomInfo).toBeNull();
  } finally { app.close(); }
});

it("retains the chosen episode, query and hash when creating, and retries a failed request", async () => {
  window.history.replaceState(null, "", "/watch?episode=1&kind=sp#player");
  const create = vi.spyOn(endpoints, "createWatchRoom")
    .mockRejectedValueOnce(new Error("unavailable"))
    .mockResolvedValueOnce({ ok: true, room });
  const app = mount();
  try {
    await act(() => app.read().createRoom());
    expect(app.read().roomError).toBe("unavailable");
    await act(() => app.read().createRoom());
    expect(app.read().roomInfo).toEqual(room);
    expect(app.read().roomError).toBe("");
    expect(create).toHaveBeenCalledTimes(2);
    expect(window.location.href).toContain("/watch?episode=1&kind=sp&room=test#player");
  } finally { app.close(); }
});

it.each(["host", "guest"] as const)("cleans up %s on leave and only lets a host close the room", async role => {
  const close = vi.spyOn(endpoints, "closeWatchRoom").mockResolvedValue({ ok: true });
  const app = mount(role);
  try {
    await act(() => app.read().leaveRoom());
    expect(close).toHaveBeenCalledTimes(role === "host" ? 1 : 0);
    expect(app.resetPlayback).toHaveBeenCalledTimes(1);
    expect(app.setRoomId).toHaveBeenCalledWith("");
  } finally { app.close(); }
});
