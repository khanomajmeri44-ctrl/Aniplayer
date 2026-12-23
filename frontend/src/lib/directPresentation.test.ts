import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DirectPresentationRecovery, type DirectPresentationState } from "./directPresentation";

const buffered = (start = 30, end = 49.272) => ({ length: 1, start: () => start, end: () => end });
function harness(patch: Partial<DirectPresentationState> = {}) {
  const state: DirectPresentationState = {
    source: "direct:E1", time: 34.68, frames: 116, absolutePosition: 34.68,
    intent: true, terminal: false, paused: false, seeking: false,
    controlledSeeking: false, loading: false, online: true, ended: false,
    visible: true, guest: false, presented: true, bufferGate: false,
    readyState: 4, buffered: buffered(), ...patch,
  };
  const events: Array<{ action: string; position: number }> = [];
  const recovery = new DirectPresentationRecovery(() => state, {
    nudge(position) { events.push({ action: "nudge", position }); state.time = position; state.absolutePosition = position; },
    reload(position) {
      events.push({ action: "reload", position });
      // HTMLMediaElement.load resets decoding but keeps the same direct src.
      state.loading = true; state.paused = true; state.time = 0; state.frames = 0; state.readyState = 0;
    },
    giveUp() { events.push({ action: "give-up", position: state.absolutePosition }); state.terminal = true; },
  }, { now: Date.now });
  return { state, events, recovery };
}
beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); });

describe("buffered direct presentation recovery", () => {
  it("recovers the captured silent freeze with one bounded nudge, one native reload and then stops", () => {
    const { state, events, recovery } = harness();
    vi.advanceTimersByTime(2499);
    expect(events).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(events).toEqual([{ action: "nudge", position: 34.78 }]);
    vi.advanceTimersByTime(2000);
    expect(events).toEqual([{ action: "nudge", position: 34.78 }, { action: "reload", position: 34.78 }]);
    vi.advanceTimersByTime(5000);
    expect(events).toHaveLength(2);
    // loadedmetadata applies the saved absolute target. A native reload must
    // retain the exhausted nudge/reload allowance of this same fault.
    Object.assign(state, { loading: false, paused: false, time: 34.78, frames: 3, readyState: 4 });
    vi.advanceTimersByTime(2500);
    expect(events.map((event) => event.action)).toEqual(["nudge", "reload", "give-up"]);
    expect(recovery.isGivenUp).toBe(true);
    vi.advanceTimersByTime(30_000);
    expect(events).toHaveLength(3);
    recovery.detach();
  });

  it.each([
    ["paused", { paused: true }], ["native seeking", { seeking: true }],
    ["controlled seek", { controlledSeeking: true }], ["preparing", { loading: true }],
    ["offline", { online: false }], ["user pause intent", { intent: false }],
    ["ended", { ended: true }], ["hidden document", { visible: false }],
    ["room guest", { guest: true }], ["unpresented source", { presented: false }],
    ["terminal error", { terminal: true }], ["buffer gate", { bufferGate: true }],
    ["no future data", { readyState: 2 }], ["no current buffer", { buffered: buffered(40, 49) }],
    ["buffer below one second", { buffered: buffered(30, 35) }], ["HLS source", { source: null }],
  ] satisfies Array<[string, Partial<DirectPresentationState>]>) ("does not recover %s", (_name, patch) => {
    const { events, recovery } = harness(patch);
    vi.advanceTimersByTime(20_000);
    expect(events).toEqual([]);
    recovery.detach();
  });

  it("healthy time and decoded frames do not request any recovery", () => {
    const { state, events, recovery } = harness({ time: 30, frames: 0 });
    for (let tick = 0; tick < 120; tick++) {
      state.time += .5; state.frames! += 12;
      state.absolutePosition = state.time;
      state.buffered = buffered(state.time - 2, state.time + 15);
      vi.advanceTimersByTime(500);
    }
    expect(events).toEqual([]);
    recovery.detach();
  });

  it("restores a fault allowance only after sustained real frame advancement", () => {
    const { state, events, recovery } = harness();
    vi.advanceTimersByTime(2500);
    for (let tick = 0; tick < 62; tick++) {
      state.time += .5; state.frames! += 12;
      state.absolutePosition = state.time;
      state.buffered = buffered(state.time - 2, state.time + 15);
      vi.advanceTimersByTime(500);
    }
    vi.advanceTimersByTime(2000);
    expect(events.map((event) => event.action)).toEqual(["nudge", "nudge"]);
    recovery.detach();
  });

  it("clears the timer on detach so outgoing sources cannot mutate the next video", () => {
    const { events, recovery } = harness();
    vi.advanceTimersByTime(1500);
    recovery.detach();
    expect(vi.getTimerCount()).toBe(0);
    vi.advanceTimersByTime(20_000);
    expect(events).toEqual([]);
  });

  it("ignores an already queued callback after detach", () => {
    let queuedTick = () => {};
    const read = vi.fn();
    const cancel = vi.fn();
    const reload = vi.fn();
    const recovery = new DirectPresentationRecovery(read, { nudge: vi.fn(), reload, giveUp: vi.fn() }, {
      schedule: (tick) => { queuedTick = tick; return cancel; },
    });
    recovery.detach();
    queuedTick();
    expect(cancel).toHaveBeenCalledOnce();
    expect(read).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });

  it("a user pause during reload prevents recovery without renewing the same-source allowance", () => {
    const { state, events, recovery } = harness();
    vi.advanceTimersByTime(4500);
    expect(events.map((event) => event.action)).toEqual(["nudge", "reload"]);
    // The saved position survives native time=0. A pause arriving before
    // loadedmetadata must neither trigger another load nor restore play intent.
    expect(state.time).toBe(0);
    expect(state.absolutePosition).toBe(34.78);
    state.intent = false;
    Object.assign(state, { loading: false, paused: true, time: 34.78, frames: 3, readyState: 4 });
    vi.advanceTimersByTime(20_000);
    expect(events).toHaveLength(2);
    expect(state.intent).toBe(false);
    // A later user play still owns the original exhausted fault allowance.
    Object.assign(state, { intent: true, paused: false });
    vi.advanceTimersByTime(2500);
    expect(events.at(-1)?.action).toBe("give-up");
    recovery.detach();
  });

  it("a seek in the same source suspends detection and preserves the recovery allowance and latest target", () => {
    const { state, events, recovery } = harness();
    vi.advanceTimersByTime(2500);
    Object.assign(state, { controlledSeeking: true, seeking: true, time: 40, absolutePosition: 40 });
    vi.advanceTimersByTime(10_000);
    expect(events).toHaveLength(1);
    Object.assign(state, { controlledSeeking: false, seeking: false, frames: 120 });
    vi.advanceTimersByTime(2500);
    expect(events.at(-1)).toEqual({ action: "reload", position: 40 });
    expect(state.absolutePosition).toBe(40);
    recovery.detach();
  });

  it("source changes receive a fresh baseline and cannot carry the outgoing fault into an encoder", () => {
    const { state, events, recovery } = harness();
    vi.advanceTimersByTime(2500);
    state.source = null;
    vi.advanceTimersByTime(10_000);
    expect(events.map((event) => event.action)).toEqual(["nudge"]);
    Object.assign(state, { source: "direct:E2", time: 40, frames: 400, absolutePosition: 40, buffered: buffered(35, 60) });
    vi.advanceTimersByTime(2499);
    expect(events).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(events.at(-1)).toEqual({ action: "nudge", position: 40.1 });
    recovery.detach();
  });

  it("only an explicit retry after give-up reloads the same direct source with its absolute target", () => {
    const { state, events, recovery } = harness();
    vi.advanceTimersByTime(4500);
    Object.assign(state, { loading: false, paused: false, time: 34.78, frames: 3, readyState: 4 });
    vi.advanceTimersByTime(2500);
    expect(recovery.isGivenUp).toBe(true);
    Object.assign(state, { absolutePosition: 34.78, intent: true, terminal: false });
    expect(recovery.userRetry()).toBe(true);
    expect(recovery.isGivenUp).toBe(false);
    expect(events.at(-1)).toEqual({ action: "reload", position: 34.78 });
    expect(recovery.userRetry()).toBe(false);
    recovery.detach();
  });
});
