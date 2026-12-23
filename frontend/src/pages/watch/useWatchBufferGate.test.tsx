// @vitest-environment happy-dom
import { act, createElement, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useWatchBufferGate, type BufferGatePorts } from './useWatchBufferGate';
let root: Root;
let container: HTMLDivElement;
let gate: ReturnType<typeof useWatchBufferGate>;
let state: ReturnType<BufferGatePorts['snapshot']>;
let ports: BufferGatePorts;
let intent: boolean;
let attempt: number;
let identity: string;
function Harness() { const value = useWatchBufferGate(identity, ports); useEffect(() => { gate = value; }); return null; }
async function flush(action: () => void) { await act(async () => { action(); await Promise.resolve(); }); }
beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); vi.useFakeTimers();
  container = document.createElement('div'); document.body.append(container); root = createRoot(container);
  const video = document.createElement('video');
  Object.defineProperties(video, { readyState: { value: 1, configurable: true }, paused: { value: true, configurable: true }, buffered: { value: { length: 0 }, configurable: true } });
  state = { video, terminal: false, hostPaused: false, preparing: false, duration: 1400, sourceStart: 0, active: false,
    frontier: 0, firstFrame: 0, mode: 'manual', guest: false, burn: false, quality: 1080, weak: false };
  intent = true; attempt = 1; identity = 'one';
  ports = { snapshot: () => state, intent: () => intent, attempt: () => attempt, seeking: () => false, position: () => 300,
    recover: vi.fn(() => Promise.resolve(true)), startLoad: vi.fn(), failed: vi.fn(), rejected: vi.fn(), record: vi.fn() };
  await flush(() => root.render(createElement(Harness)));
});
afterEach(async () => { await flush(() => root.unmount()); container.remove(); vi.useRealTimers(); vi.unstubAllGlobals(); });
function buffer(seconds: number) {
  Object.defineProperties(state.video!, { readyState: { value: 2, configurable: true }, buffered: { value: { length: 1, start: () => 0, end: () => seconds }, configurable: true } });
}
it('does not blame the encoder when the encoded frontier already covers the buffer target', async () => {
  state.active = true; state.frontier = 900;
  await flush(() => gate.schedule('rebuffer'));
  expect(gate.bufferNotice).toContain('缓冲');
  expect(gate.bufferNotice).not.toContain('编码');
});
it('lets a pending segment finish instead of aborting it after six seconds without appended data', async () => {
  const restart = vi.fn(); ports.startLoad = restart;
  state.active = true; state.frontier = 900; state.requestPending = true;
  await flush(() => gate.schedule('rebuffer'));
  await act(async () => { await vi.advanceTimersByTimeAsync(25_000); });
  expect(restart).not.toHaveBeenCalled();
  expect(ports.recover).not.toHaveBeenCalled();
  expect(gate.bufferNotice).toContain('缓冲');
  state.requestPending = false;
  await act(async () => { await vi.advanceTimersByTimeAsync(6_500); });
  expect(restart).toHaveBeenCalledOnce();
  expect(ports.recover).not.toHaveBeenCalled();
});
it('does not invoke guest ready when the host pauses during the wait', async () => {
  const ready = vi.fn(); state.guest = true;
  await flush(() => gate.schedule('first-play', ready));
  state.hostPaused = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  expect(ready).not.toHaveBeenCalled(); expect(gate.bufferNotice).toBeNull();
});
it('cancels the evaluator and clears both local waiting presentations', async () => {
  await flush(() => { gate.schedule('rebuffer'); gate.setTranscodeCatchingUp(true); });
  await flush(() => { intent = false; gate.cancel(); });
  buffer(60); await act(async () => { await vi.advanceTimersByTimeAsync(20_000); });
  expect(gate.bufferNotice).toBeNull(); expect(gate.transcodeCatchingUp).toBe(false);
  expect(gate.bufferGateTimerRef.current).toBeNull(); expect(gate.bufferGateEvaluateRef.current).toBeNull();
});
it('does not publish ready after a pending play promise is replaced by another source', async () => {
  buffer(60); let resolve!: () => void;
  vi.spyOn(state.video!, 'play').mockImplementation(() => new Promise<void>(done => { resolve = done; }));
  const ready = vi.fn(); await flush(() => gate.schedule('first-play', ready));
  await flush(() => { attempt++; gate.cancel(); resolve(); });
  expect(ready).not.toHaveBeenCalled(); expect(gate.bufferNotice).toBeNull();
});
it('clears the old feedback on identity replacement and discards late progress', async () => {
  await flush(() => gate.schedule('first-play'));
  const old = gate.bufferGateEvaluateRef.current!;
  identity = 'two'; await flush(() => root.render(createElement(Harness)));
  buffer(60); const play = vi.spyOn(state.video!, 'play'); await flush(old);
  expect(play).not.toHaveBeenCalled(); expect(gate.bufferNotice).toBeNull();
});
it('exposes an autoplay rejection and allows a real subsequent play request', async () => {
  buffer(60); const play = vi.spyOn(state.video!, 'play').mockRejectedValueOnce(new DOMException('denied', 'NotAllowedError')).mockResolvedValue(undefined);
  await flush(() => gate.schedule('first-play'));
  expect(gate.autoplayBlocked).toBe(true); expect(gate.bufferNotice).toBeNull();
  await flush(() => gate.schedule('first-play'));
  expect(gate.autoplayBlocked).toBe(false); expect(play).toHaveBeenCalledTimes(2);
});
it('still requires the recovery buffer rather than letting a manual request bypass it', async () => {
  buffer(3); const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('rebuffer'));
  expect(play).not.toHaveBeenCalled(); expect(gate.bufferNotice).toContain('缓冲');
  buffer(8); await flush(() => gate.bufferGateEvaluateRef.current?.()); expect(play).toHaveBeenCalledOnce();
});
it('uses initial source metadata and pending absolute target before a React metadata render', async () => {
  await flush(() => gate.schedule('first-play', undefined, { file: { height: 1080, codec_name: 'h264', pix_fmt: 'yuv420p', audio_codec: 'aac' }, quality: 1080 }));
  await act(async () => { await vi.advanceTimersByTimeAsync(4100); });
  expect(ports.recover).toHaveBeenCalledWith(300, 1080, null, null, undefined, 'original-hls');
});
it('does not play head data while a saved resume target still awaits metadata application', async () => {
  buffer(60); state.resumePending = true;
  const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('first-play'));
  expect(play).not.toHaveBeenCalled(); expect(gate.bufferNotice).toContain('恢复播放位置');
});
it('does not clear a newer host-pause presentation when a prior play resolves late', async () => {
  buffer(60); let resolve!: () => void;
  vi.spyOn(state.video!, 'play').mockImplementation(() => new Promise<void>(done => { resolve = done; }));
  const ready = vi.fn(); await flush(() => gate.schedule('first-play', ready));
  state.hostPaused = true; await flush(resolve); expect(ready).not.toHaveBeenCalled();
});

it('ends local waiting immediately when a source failure becomes visible', async () => {
  await flush(() => gate.schedule('rebuffer'));
  expect(gate.bufferNotice).not.toBeNull();
  state.terminal = true; await flush(() => root.render(createElement(Harness)));
  expect(gate.bufferNotice).toBeNull(); expect(gate.bufferGateTimerRef.current).toBeNull();
});

it('actual advancing playback clears stale waits and retires the old evaluator', async () => {
  await flush(() => { gate.schedule('rebuffer'); gate.setTranscodeCatchingUp(true); });
  const stale = gate.bufferGateEvaluateRef.current!;
  Object.defineProperty(state.video!, 'paused', { value: false, configurable: true });
  await flush(() => { expect(gate.observedAdvance(state.video!)).toBe(true); });
  expect(gate.bufferNotice).toBeNull(); expect(gate.transcodeCatchingUp).toBe(false);
  expect(gate.bufferGateTimerRef.current).toBeNull(); expect(gate.bufferGateEvaluateRef.current).toBeNull();
  const pause = vi.spyOn(state.video!, 'pause'); await flush(stale);
  await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  expect(pause).not.toHaveBeenCalled();
});

it('does not let preview, seek, old-source frames or unfulfilled authority clear a wait', async () => {
  await flush(() => gate.schedule('rebuffer'));
  const video = state.video!;
  expect(gate.observedAdvance(video)).toBe(false);
  Object.defineProperty(video, 'paused', { value: false, configurable: true });
  expect(gate.observedAdvance(document.createElement('video'))).toBe(false);
  for (const field of ['preparing', 'resumePending', 'terminal', 'hostPaused'] as const) {
    state[field] = true; expect(gate.observedAdvance(video)).toBe(false); state[field] = false;
  }
  Object.defineProperty(video, 'seeking', { value: true, configurable: true });
  expect(gate.observedAdvance(video)).toBe(false);
  Object.defineProperty(video, 'seeking', { value: false, configurable: true });
  intent = false; expect(gate.observedAdvance(video)).toBe(false);
  expect(gate.bufferNotice).not.toBeNull();
});

it('preserves the matching ready callback when a frame arrives before play resolves', async () => {
  buffer(60); let resolve!: () => void;
  vi.spyOn(state.video!, 'play').mockImplementation(() => new Promise<void>(done => { resolve = done; }));
  const ready = vi.fn(); await flush(() => gate.schedule('first-play', ready));
  Object.defineProperty(state.video!, 'paused', { value: false, configurable: true });
  await flush(() => { gate.observedAdvance(state.video!); resolve(); });
  expect(ready).toHaveBeenCalledOnce();
});

it('ignores a late play rejection once actual playback has retired that wait', async () => {
  buffer(60); let reject!: (reason: unknown) => void;
  vi.spyOn(state.video!, 'play').mockImplementation(() => new Promise<void>((_done, failed) => { reject = failed; }));
  await flush(() => gate.schedule('first-play'));
  Object.defineProperty(state.video!, 'paused', { value: false, configurable: true });
  await flush(() => { gate.observedAdvance(state.video!); reject(new DOMException('interrupted', 'AbortError')); });
  expect(gate.bufferGateTimerRef.current).toBeNull(); expect(gate.autoplayBlocked).toBe(false);
});

it('requests playback after the bounded ongoing-encoding wait while keeping feedback until real advancement', async () => {
  state.active = true; state.frontier = 500; state.requestPending = true;
  const record = vi.fn(); ports.record = record;
  buffer(3); const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('rebuffer'));
  await act(async () => { await vi.advanceTimersByTimeAsync(14500); });
  expect(play).not.toHaveBeenCalled();
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  expect(play).toHaveBeenCalledOnce();
  expect(record).toHaveBeenCalledWith('buffer_gate_pass', 8, expect.stringContaining('reason=max-wait'));
  expect(gate.bufferNotice).toContain('缓冲');
});

it('does not inherit an old source wait allowance after identity replacement', async () => {
  state.active = true; state.frontier = 500; state.requestPending = true;
  buffer(3); const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('rebuffer'));
  await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
  identity = 'replacement'; attempt++;
  await flush(() => root.render(createElement(Harness)));
  await flush(() => gate.schedule('rebuffer'));
  await act(async () => { await vi.advanceTimersByTimeAsync(14500); });
  expect(play).not.toHaveBeenCalled();
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  expect(play).toHaveBeenCalledOnce();
});

it.each([false, true])('continues a healthy paused decoded source without rebuilding the start buffer (weak=%s)', async weak => {
  state.firstFrame = 1; state.weak = weak; buffer(.5);
  const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('resume'));
  expect(play).toHaveBeenCalledOnce(); expect(gate.bufferNotice).toBeNull();
});
it('keeps a real recovery requirement through user pause and a later canplay resume', async () => {
  state.firstFrame = 1; buffer(0);
  const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('rebuffer'));
  await flush(() => { intent = false; gate.cancel(); });
  buffer(3); intent = true;
  await flush(() => gate.schedule('resume'));
  expect(play).not.toHaveBeenCalled(); expect(gate.bufferNotice).toContain('缓冲');
  buffer(8); await flush(() => gate.bufferGateEvaluateRef.current?.());
  expect(play).toHaveBeenCalledOnce();
});
it('clears recovery history only after confirmed advancement, allowing a later healthy pause', async () => {
  state.firstFrame = 1; buffer(8);
  const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('rebuffer'));
  Object.defineProperty(state.video!, 'paused', { configurable: true, value: false });
  await flush(() => gate.observedAdvance(state.video!));
  Object.defineProperty(state.video!, 'paused', { configurable: true, value: true });
  await flush(() => gate.cancel()); buffer(.5);
  await flush(() => gate.schedule('resume'));
  expect(play).toHaveBeenCalledTimes(2);
});
it.each(['empty', 'no-decoded-frame', 'first-frame-pending', 'resume-position-pending', 'seeking', 'preparing', 'host-paused'])(
  'does not let healthy-resume admission bypass %s', async blocked => {
    state.firstFrame = 1; buffer(.5);
    if (blocked === 'empty') buffer(0);
    if (blocked === 'no-decoded-frame') Object.defineProperty(state.video!, 'readyState', { configurable: true, value: 1 });
    if (blocked === 'first-frame-pending') state.firstFrame = 0;
    if (blocked === 'resume-position-pending') state.resumePending = true;
    if (blocked === 'seeking') Object.defineProperty(state.video!, 'seeking', { configurable: true, value: true });
    if (blocked === 'preparing') state.preparing = true;
    if (blocked === 'host-paused') state.hostPaused = true;
    const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
    await flush(() => gate.schedule('resume')); expect(play).not.toHaveBeenCalled();
  },
);
it.each(['attempt', 'identity'])('does not carry old-source recovery into a different %s', async change => {
  state.firstFrame = 1; buffer(0); await flush(() => gate.schedule('rebuffer'));
  if (change === 'attempt') attempt++;
  else { identity = 'new'; await flush(() => root.render(createElement(Harness))); }
  state.firstFrame = 1; buffer(.5); const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('resume')); expect(play).toHaveBeenCalledOnce();
});

it('plays actual buffered media at a validated final transcode tail while retaining source duration', async () => {
  state.active = true; state.duration = 1420.44; state.sourceStart = 1416; state.frontier = 1419.92;
  Object.assign(state, { completedEnd: 1419.92 });
  state.video!.currentTime = 3.915543;
  buffer(4.010543);
  const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('first-play'));
  expect(play).toHaveBeenCalledOnce();
  expect(state.duration).toBe(1420.44);
});

it.each(['empty', 'host', 'resume', 'seeking', 'inactive'])(
  'retains the %s guard when an earlier lease reported a completed tail', async guard => {
    state.active = guard !== 'inactive'; state.duration = 1420.44; state.sourceStart = 1416; state.frontier = 1419.92;
    state.completedEnd = 1419.92; state.video!.currentTime = 3.915543;
    buffer(guard === 'empty' ? 0 : 4.010543);
    if (guard === 'inactive') state.duration = 1430;
    if (guard === 'host') state.hostPaused = true;
    if (guard === 'resume') state.resumePending = true;
    if (guard === 'seeking') Object.defineProperty(state.video!, 'seeking', { configurable: true, value: true });
    const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
    await flush(() => gate.schedule('first-play'));
    expect(play).not.toHaveBeenCalled();
  });

it.each(['first-play', 'rebuffer'] as const)('keeps actual final PTS playable beyond the rounded manifest frontier during %s', async phase => {
  state.active = true; state.duration = 1420.44; state.sourceStart = 1416; state.frontier = 1419.92;
  state.completedEnd = 1419.92; state.video!.currentTime = 3.95;
  Object.defineProperty(state.video!, 'duration', { configurable: true, value: 4.010543 });
  buffer(4.010543);
  const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule(phase));
  expect(play).toHaveBeenCalledOnce();
});

it('starts a seek on a healthy weak-network attachment after four decoded-ready seconds', async () => {
  state.weak = true;
  state.firstFrame = 1;
  const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  buffer(3.8);
  await flush(() => gate.schedule('seek'));
  expect(play).not.toHaveBeenCalled();
  buffer(4);
  await flush(() => gate.bufferGateEvaluateRef.current?.());
  expect(play).toHaveBeenCalledOnce();
});

it.each(['startup', 'room guest', 'actual recovery'])('retains the weak buffer requirement for %s', async phase => {
  state.weak = true;
  state.firstFrame = phase === 'startup' ? 0 : 1;
  state.guest = phase === 'room guest';
  const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  buffer(4);
  if (phase === 'actual recovery') await flush(() => gate.schedule('rebuffer'));
  await flush(() => gate.schedule(phase === 'startup' ? 'first-play' : 'seek'));
  expect(play).not.toHaveBeenCalled();
});

it.each([false, true])('lets the host take over a waiting personal resume, HLS=%s', async hls => {
  buffer(35);
  state.active = hls;
  state.sourceStart = hls ? 120 : 0;
  state.frontier = state.sourceStart + 35;
  state.resumePending = true;
  const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
  await flush(() => gate.schedule('first-play'));
  expect(play).not.toHaveBeenCalled();
  state.guest = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(550); });
  expect(play).toHaveBeenCalledOnce();
  Object.defineProperty(state.video!, 'paused', { value: false });
  await flush(() => { expect(gate.observedAdvance(state.video!)).toBe(true); });
  expect(gate.bufferNotice).toBeNull();
  expect(gate.bufferGateEvaluateRef.current).toBeNull();
  state.guest = false;
  await flush(() => { expect(gate.observedAdvance(state.video!)).toBe(false); });
});

it.each(['host', 'preparing', 'seeking', 'empty', 'terminal', 'intent'])(
  'retains %s guard when guest and personal resume positions differ', async blocker => {
    state.guest = true;
    state.resumePending = true;
    if (blocker !== 'empty') buffer(45);
    if (blocker === 'host') state.hostPaused = true;
    if (blocker === 'terminal') state.terminal = true;
    if (blocker === 'intent') intent = false;
    if (blocker === 'preparing') state.preparing = true;
    if (blocker === 'seeking') Object.defineProperty(state.video!, 'seeking', { value: true });
    const play = vi.spyOn(state.video!, 'play').mockResolvedValue(undefined);
    await flush(() => gate.schedule('first-play'));
    await act(async () => { await vi.advanceTimersByTimeAsync(800); });
    expect(play).not.toHaveBeenCalled();
    expect(gate.bufferNotice ?? '').not.toContain('恢复播放位置');
  },
);
