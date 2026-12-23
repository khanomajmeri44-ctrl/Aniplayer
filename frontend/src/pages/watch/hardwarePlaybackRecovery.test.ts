import { expect, it } from "vitest";
import { HardwarePlaybackRecovery } from "./hardwarePlaybackRecovery";
import type { ActiveTranscode } from "../../lib/playerRuntime";
import type { TranscodeStatus } from "./videoTypes";

const failure: TranscodeStatus = { ok: true, key: "gpu", status: "failed", ready: false, hardware_recovery: "software" };

function fixture() {
  const recovery = new HardwarePlaybackRecovery(), lease: ActiveTranscode = { key: "gpu", clientId: "client" };
  const state = { lease: lease as ActiveTranscode | null, attempt: 1, intent: true, terminal: false, preparing: false, seeking: false, ended: false, hostPaused: false };
  const released: string[] = [], signals: AbortSignal[] = [], errors: unknown[] = [];
  const ports = { current: () => state, release: (lease: ActiveTranscode) => released.push(lease.key),
    prepare: (signal: AbortSignal) => { signals.push(signal); return Promise.resolve(true); }, failed: (error: unknown) => errors.push(error) };
  return { recovery, lease, state, ports, released, signals, errors };
}

it("releases an owned failed request and suppresses duplicate heartbeat/status recovery", () => {
  const { recovery, lease, ports, released, signals } = fixture();
  expect(recovery.handle(failure, lease, 1, ports)).toBe(true);
  recovery.handle(failure, lease, 1, ports);
  expect(released).toEqual(["gpu"]); expect(signals).toHaveLength(1);
});

it.each(["paused", "superseded", "replaced"])("suppresses %s requests without consuming the next valid recovery", mode => {
  const { recovery, lease, state, ports, signals } = fixture();
  if (mode === "paused") state.intent = false;
  if (mode === "superseded") state.attempt = 2;
  if (mode === "replaced") state.lease = { ...lease };
  expect(recovery.handle(failure, lease, 1, ports)).toBe(true);
  expect(signals).toEqual([]);
  state.intent = true; state.attempt = 1; state.lease = lease;
  recovery.handle(failure, lease, 1, ports);
  expect(signals).toHaveLength(1);
});

it("cancels a pending software preparation on pause and ignores its late error", async () => {
  const { recovery, lease, ports, signals, errors } = fixture();
  let reject!: (reason: Error) => void;
  ports.prepare = signal => { signals.push(signal); return new Promise((_, fail) => { reject = fail; }); };
  recovery.handle(failure, lease, 1, ports);
  recovery.cancel();
  expect(signals[0].aborted).toBe(true);
  reject(new Error("late decoder failure")); await Promise.resolve();
  expect(errors).toEqual([]);
});

it("fences responses issued before a pause even when play was requested again", () => {
  const { recovery, lease, ports, signals } = fixture();
  const generation = recovery.generation;
  recovery.cancel();
  expect(recovery.handle(failure, lease, 1, ports, generation)).toBe(true);
  expect(signals).toEqual([]);
});

it("leaves ordinary failed/completed statuses and other keys to existing runtime handling", () => {
  const { recovery, lease, ports, signals } = fixture();
  expect(recovery.handle({ ...failure, hardware_recovery: undefined }, lease, 1, ports)).toBe(false);
  expect(recovery.handle({ ...failure, status: "completed", ready: true }, lease, 1, ports)).toBe(false);
  expect(recovery.handle({ ...failure, key: "other" }, lease, 1, ports)).toBe(false);
  expect(signals).toEqual([]);
});

it("allows a fresh logical attempt to recover the same GPU key while deduplicating that attempt", () => {
  const { recovery, lease, state, ports, signals, released } = fixture();
  recovery.handle(failure, lease, 1, ports);
  const nextLease = { key: "gpu", clientId: "client" };
  state.lease = nextLease; state.attempt = 2;
  recovery.handle(failure, nextLease, 2, ports);
  recovery.handle(failure, nextLease, 2, ports);
  expect(signals).toHaveLength(2);
  expect(released).toEqual(["gpu", "gpu"]);
});
