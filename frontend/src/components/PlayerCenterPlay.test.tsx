// @vitest-environment happy-dom
import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import PlayerCenterPlay from './PlayerCenterPlay';

let root: Root, host: HTMLDivElement, theaterHeight: number, controlsHeight: number;
const observers = new Set<MeasuredResizeObserver>();
class MeasuredResizeObserver {
  targets = new Set<Element>();
  constructor(readonly callback: ResizeObserverCallback) { observers.add(this); }
  observe(target: Element) { this.targets.add(target); }
  unobserve(target: Element) { this.targets.delete(target); }
  disconnect() { this.targets.clear(); observers.delete(this); }
}
async function flush(action: () => void) {
  await act(async () => { action(); await Promise.resolve(); });
}
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('ResizeObserver', MeasuredResizeObserver);
  theaterHeight = 180; controlsHeight = 129;
  // Happy DOM has no geometry engine. Only the measured DOM size boundary is
  // supplied; the real owner computes placement, subscribes and cleans up.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function(this: HTMLElement) {
    return this.classList.contains('watch-theater') ? theaterHeight : 0;
  });
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function(this: HTMLElement) {
    return this.classList.contains('modern-controls') ? controlsHeight : 0;
  });
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
});
afterEach(async () => {
  await flush(() => root.unmount()); host.remove(); observers.clear();
  vi.restoreAllMocks(); vi.unstubAllGlobals();
});
async function render(disabled = false, onPlay = () => {}) {
  await flush(() => root.render(createElement('div', { className: 'watch-theater' },
    createElement(PlayerCenterPlay, { disabled, onPlay }),
    createElement('div', { className: 'modern-controls' }))));
}
async function resize(selector: string) {
  const target = host.querySelector(selector)!;
  await flush(() => { for (const observer of observers) if (observer.targets.has(target)) {
    observer.callback([], observer);
  } });
}
const button = () => host.querySelector<HTMLButtonElement>('.center-play')!;

it('fits the full hover target above the real compact toolbar with at least44px hit size', async () => {
  await render();
  const b = button(), top = Number.parseFloat(b.style.top), size = Number.parseFloat(b.style.width);
  expect(b.style.display).not.toBe('none'); expect(size).toBeGreaterThanOrEqual(44);
  expect(top - size * 1.06 / 2).toBeGreaterThanOrEqual(0);
  expect(top + size * 1.06 / 2).toBeLessThanOrEqual(51);
});

it('reacts when only the toolbar wraps and restores the target once room returns', async () => {
  await render(); controlsHeight = 150; await resize('.modern-controls');
  expect(button().style.display).toBe('none');
  controlsHeight = 80; await resize('.modern-controls');
  expect(button().style.display).not.toBe('none');
  expect(button().style.width).toBe('74px'); expect(button().style.top).toBe('50px');
});

it('tracks theater resize in layout coordinates despite rotated screen rectangles', async () => {
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ height: 900, width: 130 } as DOMRect);
  await render(); theaterHeight = 600; controlsHeight = 80; await resize('.watch-theater');
  expect(button().style.width).toBe('74px'); expect(button().style.top).toBe('260px');
});

it('keeps guest disablement and invokes the current play command once when enabled', async () => {
  const play = vi.fn(); await render(true, play); button().click(); expect(play).not.toHaveBeenCalled();
  await render(false, play); button().click(); expect(play).toHaveBeenCalledOnce();
});

it('disconnects both observed elements and ignores a queued callback after unmount', async () => {
  await render(); const observer = [...observers][0];
  expect(observer.targets.has(host.querySelector('.modern-controls')!)).toBe(true);
  await flush(() => root.unmount()); root = createRoot(host);
  expect(observers.size).toBe(0);
  const sizes = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get'); sizes.mockClear();
  observer.callback([], observer); expect(sizes).not.toHaveBeenCalled();
});

it('does not expose a pointer target before the theater has measurable space', async () => {
  theaterHeight = 0; await render(); expect(button().style.display).toBe('none');
  theaterHeight = 180; await resize('.watch-theater'); expect(button().style.display).not.toBe('none');
});

it('remeasures on window resize without ResizeObserver and removes that listener on unmount', async () => {
  vi.stubGlobal('ResizeObserver', undefined);
  await render(); theaterHeight = 600; controlsHeight = 80;
  await flush(() => { window.dispatchEvent(new Event('resize')); });
  expect(button().style.top).toBe('260px');
  await flush(() => root.unmount()); root = createRoot(host);
  const sizes = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get'); sizes.mockClear();
  window.dispatchEvent(new Event('resize')); expect(sizes).not.toHaveBeenCalled();
});
