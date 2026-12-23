import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { PlayerTimeline } from "./playerTimeline";
import { SeekPreview } from "./seekPreview";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

function fixture(apply?: (value: number) => Promise<void>) {
  const timeline = new PlayerTimeline();
  const written: number[] = [], errors: unknown[] = [], settled: boolean[] = [];
  let seeking = false;
  const control = new SeekPreview({
    preview: value => { seeking = true; timeline.update(value, 1400); },
    apply: async value => { written.push(value); await apply?.(value); },
    settled: keyboard => { seeking = false; settled.push(keyboard); },
    failed: error => { errors.push(error); },
  });
  const tick = (position: number) => { if (!seeking) timeline.update(position); };
  return { control, timeline, written, errors, settled, tick };
}

it("flushes a preview and resumes real clock updates without pointerup", async () => {
  const f = fixture();
  f.control.preview(0);
  f.tick(13);
  expect(f.timeline.getSnapshot().position).toBe(0);
  f.control.flush();
  await vi.advanceTimersByTimeAsync(0);
  f.tick(14.5);
  expect(f.timeline.getSnapshot().position).toBe(14.5);
  expect(f.written).toEqual([0]);
});

it("flushes the pending pointer commit once across capture loss and blur", async () => {
  const f = fixture();
  f.control.preview(20);
  f.control.commit(20);
  f.control.flush();
  f.control.flush();
  await vi.advanceTimersByTimeAsync(500);
  expect(f.written).toEqual([20]);
  f.tick(21);
  expect(f.timeline.getSnapshot().position).toBe(21);
});

it("cancels a pending seek on source change instead of applying it to new media", async () => {
  const f = fixture();
  f.control.preview(300);
  f.control.commit(300, 480, true);
  f.control.cancel();
  await vi.advanceTimersByTimeAsync(500);
  f.tick(2);
  expect(f.written).toEqual([]);
  expect(f.settled).toEqual([true]);
  expect(f.timeline.getSnapshot().position).toBe(2);
});

it("does not let an old rejected seek release a newer preview or show its error", async () => {
  let rejectOld!: (error: Error) => void;
  const f = fixture(() => new Promise<void>((_resolve, reject) => { rejectOld = reject; }));
  f.control.commit(100, 0);
  f.control.preview(200);
  rejectOld(new Error("outgoing source"));
  await vi.advanceTimersByTimeAsync(0);
  f.tick(101);
  expect(f.timeline.getSnapshot().position).toBe(200);
  expect(f.errors).toEqual([]);
  f.control.cancel();
});

it("replaces an old keyboard debounce with the latest input on blur", async () => {
  const f = fixture();
  f.control.commit(10, 480, true);
  f.control.preview(20);
  f.control.flush();
  await vi.advanceTimersByTimeAsync(500);
  expect(f.written).toEqual([20]);
  expect(f.settled).toEqual([true]);
});

it("does not let an old successful seek release a new preview", async () => {
  let resolveOld!: () => void;
  const f = fixture(() => new Promise<void>(resolve => { resolveOld = resolve; }));
  f.control.commit(100, 0);
  f.control.preview(200);
  resolveOld();
  await vi.advanceTimersByTimeAsync(0);
  f.tick(101);
  expect(f.timeline.getSnapshot().position).toBe(200);
  expect(f.settled).toEqual([]);
  f.control.cancel();
});

it("reports a current seek failure and releases the clock", async () => {
  const f = fixture(() => Promise.reject(new Error("seek failed")));
  f.control.commit(100, 0);
  await vi.advanceTimersByTimeAsync(0);
  expect(String(f.errors[0])).toBe("Error: seek failed");
  f.tick(30);
  expect(f.timeline.getSnapshot().position).toBe(30);
});
