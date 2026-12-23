import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { WatchRoomSync, type RoomSyncCommand } from "./watchRoomSync";

const media = [7, 3, 0] as const;
const prepare: RoomSyncCommand = { type: "room_sync", phase: "prepare", revision: 1, media,
  position: 50.5, playback_rate: 1, playing: true, server_time: 1_000, deadline: 1_008 };
const start: RoomSyncCommand = { ...prepare, phase: "start", start_at: 1_001, ready_count: 2, expected_count: 2 };
beforeEach(() => vi.useFakeTimers({ toFake: ["performance", "setTimeout", "clearTimeout"] }));
afterEach(() => vi.useRealTimers());

type Prepare = (command: RoomSyncCommand, signal: AbortSignal) => Promise<boolean>;
function setup(prepareMedia = vi.fn<Prepare>(() => Promise.resolve(true))) {
  const apply = vi.fn(), canceled = vi.fn(), send = vi.fn(() => true);
  const sync = new WatchRoomSync({ prepare: prepareMedia, apply, canceled });
  const transport = { send };
  sync.connect("room", media, transport);
  sync.receive({ type: "sync_supported", version: 1, server_time: 1_000, snapshot: null });
  return { sync, send, apply, canceled, prepareMedia, transport };
}

it("buffers first and starts only on the server clock", async () => {
  const { sync, send, apply } = setup();
  sync.receive(prepare);
  await Promise.resolve();
  expect(send).toHaveBeenCalledWith({ type: "sync_ready", revision: 1 });
  expect(sync.holding).toBe(true);
  sync.receive(start);
  await vi.advanceTimersByTimeAsync(999);
  expect(apply).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(apply).toHaveBeenCalledWith(start);
  expect(sync.holding).toBe(false);
  sync.receive(start);
  expect(apply).toHaveBeenCalledOnce();
});

it("ignores stale media and revisions, cancels preparation on a newer pause and ignores late readiness", async () => {
  let ready!: (ok: boolean) => void;
  const { sync, send, apply, prepareMedia } = setup(vi.fn<Prepare>(() => new Promise<boolean>(resolve => { ready = resolve; })));
  sync.receive({ ...prepare, media: [7, 2, 0] });
  expect(prepareMedia).not.toHaveBeenCalled();
  sync.receive(prepare);
  const signal = prepareMedia.mock.calls[0]?.[1];
  const pause: RoomSyncCommand = { ...prepare, phase: "pause", revision: 2, playing: false };
  sync.receive(pause);
  expect(signal.aborted).toBe(true);
  expect(apply).toHaveBeenCalledWith(pause);
  ready(true);
  await Promise.resolve();
  sync.receive(start);
  expect(send).not.toHaveBeenCalledWith({ type: "sync_ready", revision: 1 });
  expect(apply).toHaveBeenCalledOnce();
});

it("lets a late client finish its local buffer without applying a stale start on reconnect", async () => {
  let ready!: (ok: boolean) => void;
  const { sync, apply, transport } = setup(vi.fn<Prepare>(() => new Promise<boolean>(resolve => { ready = resolve; })));
  sync.receive(start);
  await vi.advanceTimersByTimeAsync(1_200);
  expect(apply).not.toHaveBeenCalled();
  expect(sync.positionNow(start)).toBeCloseTo(50.7);
  ready(true);
  await vi.advanceTimersByTimeAsync(0);
  expect(apply).toHaveBeenCalledWith(start);
  sync.disconnect(transport);
  sync.connect("room", media, transport);
  sync.receive({ type: "sync_supported", version: 1, server_time: 1_001.2, snapshot: start });
  expect(apply).toHaveBeenCalledOnce();
});

it("checks the active source again at start after a quality or lease change", async () => {
  let sourceReady = true;
  let preparedAgain!: (ok: boolean) => void;
  const prepareMedia = vi.fn<Prepare>(() => Promise.resolve(true))
    .mockImplementationOnce(() => Promise.resolve(true))
    .mockImplementationOnce(() => new Promise<boolean>(resolve => { preparedAgain = resolve; }));
  const { sync, apply, canceled } = setup();
  sync.bind({ prepare: prepareMedia, apply, canceled, readyNow: () => sourceReady });
  sync.receive(prepare);
  await Promise.resolve();
  sync.receive(start);
  sourceReady = false;
  await vi.advanceTimersByTimeAsync(1_000);
  expect(apply).not.toHaveBeenCalled();
  expect(prepareMedia).toHaveBeenCalledTimes(2);
  sourceReady = true;
  preparedAgain(true);
  await vi.advanceTimersByTimeAsync(0);
  expect(apply).toHaveBeenCalledOnce();
});
