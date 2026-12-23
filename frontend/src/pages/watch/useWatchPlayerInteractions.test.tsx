// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useWatchPlayerInteractions } from './useWatchPlayerInteractions';

let root: Root, host: HTMLDivElement, mobile: boolean, role: 'host' | 'guest' | null, intent: boolean;
const video = { current: null as HTMLVideoElement | null }, theater = { current: null as HTMLDivElement | null };
const preview = vi.fn(), commit = vi.fn(), recover = vi.fn(), remember = vi.fn(), toggle = vi.fn();
function Fixture({ identity = 'episode-one' }: { identity?: string }) {
  const controls = useWatchPlayerInteractions({ identity, video, theater, role: () => role, loading: () => false,
    intent: () => intent, updateIntent: value => { intent = value; }, recover, rememberAudio: remember,
    togglePlay: toggle, toggleDanmaku() {}, position: () => 30, duration: () => 100, seekResume() {}, previewSeek: preview, commitSeek: commit });
  return <div ref={theater} onClick={controls.handleSurfaceClick} onPointerDown={controls.handleGestureStart}
    onPointerMove={controls.handleGestureMove} onPointerUp={controls.finishGesture} onPointerCancel={controls.finishGesture}
    onLostPointerCapture={event => controls.stopTouchGesture(event.pointerId)}>
    <video ref={video} /><output>{controls.gestureHud}</output>
    <button className="modern-controls" onClick={() => { void controls.toggleFullscreen(); }}>fullscreen</button>
  </div>;
}
beforeEach(async () => {
  vi.useFakeTimers(); vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  mobile = false; role = null; intent = false;
  for (const mock of [preview, commit, recover, remember, toggle]) mock.mockClear();
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: query.includes('max-width') ? mobile : !mobile }));
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
  await act(async () => { return await Promise.resolve(root.render(<Fixture />)); });
});
afterEach(async () => {
  await act(async () => { return await Promise.resolve(root.unmount()); });
  expect(vi.getTimerCount()).toBe(0);
  host.remove(); vi.useRealTimers(); vi.unstubAllGlobals();
});
async function key(type: string, key: string) { await act(async () => { return await Promise.resolve(window.dispatchEvent(new KeyboardEvent(type, { key }))); }); }
async function pointer(type: string, id: number, x = 0, y = 0) {
  await act(async () => { return await Promise.resolve(theater.current!.dispatchEvent(new PointerEvent(type, { bubbles: true, pointerId: id, pointerType: 'touch', clientX: x, clientY: y }))); });
}
it('keeps short seek and long-hold restoration distinct, including originally paused playback', async () => {
  video.current!.playbackRate = 1.25;
  await key('keydown', 'ArrowRight'); await key('keyup', 'ArrowRight');
  expect(preview).toHaveBeenCalledWith(33); expect(commit).toHaveBeenCalledWith(33, 0, true);
  preview.mockClear();
  await key('keydown', 'ArrowRight'); await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  expect(video.current!.playbackRate).toBe(2.5); expect(intent).toBe(true); expect(recover).toHaveBeenCalledOnce();
  await key('keyup', 'ArrowRight');
  expect(video.current!.playbackRate).toBe(1.25); expect(intent).toBe(false); expect(preview).not.toHaveBeenCalled();
});
it('accumulates rapid arrow presses without waiting for a debounce', async () => {
  await key('keydown', 'ArrowLeft');
  await key('keydown', 'ArrowLeft');
  expect(preview).toHaveBeenLastCalledWith(24);
  expect(commit).toHaveBeenLastCalledWith(24, 0, true);
  expect(commit.mock.calls.map(call => call[1])).toEqual([0, 0]);
});
it('keeps guest authority and text inputs from changing playback through shortcuts', async () => {
  role = 'guest';
  await key('keydown', 'ArrowRight'); await act(async () => { await vi.advanceTimersByTimeAsync(600); }); await key('keyup', 'ArrowRight');
  expect(preview).not.toHaveBeenCalled(); expect(recover).not.toHaveBeenCalled(); expect(host.textContent).toContain('房主');
  role = null;
  const input = document.createElement('input'); host.append(input);
  await act(async () => { return await Promise.resolve(input.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))); });
  await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  expect(video.current!.playbackRate).toBe(1); expect(recover).not.toHaveBeenCalled(); expect(preview).not.toHaveBeenCalled();
});
it('restores an active touch hold on lost capture and allows volume gestures', async () => {
  mobile = true; video.current!.playbackRate = 1.5;
  await pointer('pointerdown', 1);
  await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  expect(video.current!.playbackRate).toBe(2);
  await pointer('lostpointercapture', 1);
  expect(video.current!.playbackRate).toBe(1.5);
  theater.current!.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 200 } as DOMRect);
  video.current!.volume = 0.2;
  await pointer('pointerdown', 2, 300, 150); await pointer('pointermove', 2, 300, 100); await pointer('pointerup', 2, 300, 100);
  expect(video.current!.volume).toBeGreaterThan(0.2); expect(remember).toHaveBeenCalled();
});
it('keeps surface clicks separate from chrome and cancels delayed input on unmount', async () => {
  await act(async () => { return await Promise.resolve(video.current!.dispatchEvent(new MouseEvent('click', { bubbles: true }))); });
  await act(async () => { await vi.advanceTimersByTimeAsync(260); });
  expect(toggle).toHaveBeenCalledOnce();
  await act(async () => { return await Promise.resolve(host.querySelector('button')!.click()); });
  await act(async () => { await vi.advanceTimersByTimeAsync(260); });
  expect(toggle).toHaveBeenCalledOnce();
  await act(async () => { return await Promise.resolve(video.current!.dispatchEvent(new MouseEvent('click', { bubbles: true }))); });
  await act(async () => { return await Promise.resolve(root.unmount()); });
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(toggle).toHaveBeenCalledOnce();
});

it('native mp4 hold uses periodic skip instead of playbackRate to avoid buffer drain', async () => {
  const el = video.current!;
  Object.defineProperty(el, 'currentSrc', { value: 'https://host/media.mp4', configurable: true }); el.currentTime = 30; el.playbackRate = 1.25; vi.spyOn(el, 'duration', 'get').mockReturnValue(100);
  await key('keydown', 'ArrowRight'); await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  expect(el.playbackRate).toBe(1.25); expect(intent).toBe(true); expect(recover).toHaveBeenCalledOnce();
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(el.currentTime).toBe(32.5);
  await key('keyup', 'ArrowRight');
  expect(el.playbackRate).toBe(1.25); expect(intent).toBe(false);
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(el.currentTime).toBe(32.5);
});
it('blob (mse/hls) sources keep the playbackRate hold behavior', async () => {
  const el = video.current!;
  Object.defineProperty(el, 'currentSrc', { value: 'blob:https://host/media', configurable: true });
  await key('keydown', 'ArrowRight'); await act(async () => { await vi.advanceTimersByTimeAsync(600); });
  expect(el.playbackRate).toBe(2.5); expect(recover).toHaveBeenCalledOnce();
  await key('keyup', 'ArrowRight');
  expect(el.playbackRate).toBe(1);
});
it('native touch hold also skips instead of changing rate', async () => {
  mobile = true;
  const el = video.current!;
  Object.defineProperty(el, 'currentSrc', { value: 'https://host/media.mp4', configurable: true }); el.currentTime = 10; vi.spyOn(el, 'duration', 'get').mockReturnValue(100); el.playbackRate = 1.5;
  await pointer('pointerdown', 1);
  await act(async () => { await vi.advanceTimersByTimeAsync(1300); });
  expect(el.playbackRate).toBe(1.5); expect(el.currentTime).toBe(11.25);
  await pointer('lostpointercapture', 1);
  expect(el.playbackRate).toBe(1.5);
  await act(async () => { await vi.advanceTimersByTimeAsync(800); });
});

it('narrow desktop window with fine pointer still requests native fullscreen instead of soft fullscreen', async () => {
  // 桌面分屏/窄窗口: max-width:760px 为 true，但 (hover:hover) and (pointer:fine) 也为 true。
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('hover:hover') || query.includes('max-width'),
  }));
  Object.defineProperty(document, 'fullscreenEnabled', { value: true, configurable: true });
  const requestFullscreen = vi.fn().mockResolvedValue(undefined);
  theater.current!.requestFullscreen = requestFullscreen;

  await act(async () => { host.querySelector('button')!.click(); await Promise.resolve(); });
  expect(requestFullscreen).toHaveBeenCalledWith({ navigationUI: 'hide' });
  expect(document.documentElement.classList.contains('player-soft-fullscreen')).toBe(false);
});

it('retries bare requestFullscreen when navigationUI option throws TypeError before falling back to soft fullscreen', async () => {
  Object.defineProperty(document, 'fullscreenEnabled', { value: true, configurable: true });
  const requestFullscreen = vi.fn()
    .mockRejectedValueOnce(new TypeError('unsupported option'))
    .mockResolvedValueOnce(undefined);
  theater.current!.requestFullscreen = requestFullscreen;

  await act(async () => { host.querySelector('button')!.click(); await Promise.resolve(); });
  expect(requestFullscreen).toHaveBeenCalledTimes(2);
  expect(requestFullscreen).toHaveBeenNthCalledWith(1, { navigationUI: 'hide' });
  expect(requestFullscreen).toHaveBeenNthCalledWith(2);
  expect(document.documentElement.classList.contains('player-soft-fullscreen')).toBe(false);
});

it('exits soft fullscreen via Escape and toggle even after viewport widens', async () => {
  mobile = true;
  await act(async () => { host.querySelector('button')!.click(); await Promise.resolve(); });
  expect(document.documentElement.classList.contains('player-soft-fullscreen')).toBe(true);
  await key('keydown', 'Escape');
  expect(document.documentElement.classList.contains('player-soft-fullscreen')).toBe(false);

  // 再次进入软全屏后模拟窗口拉宽为桌面宽度，点击全屏按钮应优先退出软全屏而非卡死。
  await act(async () => { host.querySelector('button')!.click(); await Promise.resolve(); });
  expect(document.documentElement.classList.contains('player-soft-fullscreen')).toBe(true);
  mobile = false;
  await act(async () => { host.querySelector('button')!.click(); await Promise.resolve(); });
  expect(document.documentElement.classList.contains('player-soft-fullscreen')).toBe(false);
});
