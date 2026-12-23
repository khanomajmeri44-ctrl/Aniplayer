// @vitest-environment happy-dom
import { act, createElement, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useSubtitleFallback } from "./useSubtitleFallback";
import type { PlayerSubtitleRenderMode, SubtitleCandidate } from "../../lib/subtitleMode";

let root: Root;
let host: HTMLDivElement;
let fail: () => void;
const setLoading = vi.fn();
const setError = vi.fn();
const setSelected = vi.fn();
const setMode = vi.fn();
const items: SubtitleCandidate[] = [
  { id: 'one', language: '简体中文', render_mode: 'track' },
  { id: 'two', language: '简体中文', render_mode: 'burn' },
  { id: 'three', language: 'English', render_mode: 'track' },
];
function Harness({ identity, selected, mode, candidates, loading = false }: { identity: string; selected: string | null; mode: PlayerSubtitleRenderMode; candidates: SubtitleCandidate[]; loading?: boolean }) {
  const handleFailure = useSubtitleFallback({ identity, selected, mode, items: candidates, catalogLoading: loading, setLoading, setError, setSelected, setMode });
  useEffect(() => { fail = handleFailure; }, [handleFailure]);
  return null;
}
async function render(selected: string | null, identity = 'account:show:1:0', mode: PlayerSubtitleRenderMode = 'track', candidates = items, loading = false) {
  await act(async () => { root.render(createElement(Harness, { identity, selected, mode, candidates, loading })); await Promise.resolve(); });
}
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  [setLoading, setError, setSelected, setMode].forEach(fn => fn.mockReset());
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => { root.unmount(); await Promise.resolve(); }); host.remove(); vi.unstubAllGlobals(); });

it('keeps preferred language but recovers through a soft track even for a burn-capable candidate', async () => {
  await render('one'); fail();
  expect(setSelected).toHaveBeenCalledWith('two');
  expect(setMode).toHaveBeenCalledWith('track');
});
it('does not retry already failed candidates and ends with an accurate subtitle error', async () => {
  await render('one'); fail();
  await render('two'); fail();
  expect(setSelected).toHaveBeenLastCalledWith('three');
  setSelected.mockClear();
  await render('three'); fail();
  expect(setSelected).not.toHaveBeenCalled();
  expect(setLoading).toHaveBeenLastCalledWith(false);
  expect(setError).toHaveBeenLastCalledWith('没有可用的字幕轨道，请重试或选择其他字幕');
});
it('resets failed ownership for another account or media identity', async () => {
  await render('one'); fail();
  await render('two'); fail();
  await render('two', 'another-account:show:1:0'); fail();
  expect(setSelected).toHaveBeenLastCalledWith('one');
});
it('does not silently replace a user-selected burn or a disabled subtitle', async () => {
  await render('one', undefined, 'burn'); fail();
  await render(null); fail();
  expect(setSelected).not.toHaveBeenCalled(); expect(setMode).not.toHaveBeenCalled();
});
it('filters unavailable and unrelated candidates before fallback', async () => {
  await render('one', undefined, 'track', [items[0], { id: 'bad', language: '简体中文', usable: false },
    { id: 'wrong-file', language: '简体中文', related: false }, items[2]]);
  fail(); expect(setSelected).toHaveBeenLastCalledWith('three');
});
it('skips bitmap image subtitles during track-mode recovery', async () => {
  await render('one', undefined, 'track', [
    items[0],
    { id: 'pgs', language: '简体中文', render_mode: 'burn', image: true },
    items[2],
  ]);
  fail();
  expect(setSelected).toHaveBeenLastCalledWith('three');
  expect(setMode).toHaveBeenLastCalledWith('track');
});

it('defers the terminal verdict while the catalog is refreshing', async () => {
  await render('one', undefined, 'track', [], true);
  fail();
  expect(setError).not.toHaveBeenCalled();
  expect(setLoading).not.toHaveBeenCalledWith(false);
  expect(setSelected).not.toHaveBeenCalled();
});
it('finalizes accurately once a deferred refresh still yields no candidates', async () => {
  await render('one', undefined, 'track', [], true);
  fail();
  await render('one', undefined, 'track', [], false);
  expect(setError).toHaveBeenLastCalledWith('没有可用的字幕轨道，请重试或选择其他字幕');
  expect(setLoading).toHaveBeenLastCalledWith(false);
});
it('attaches a late-arriving candidate after a deferred refresh settles', async () => {
  await render('one', undefined, 'track', [], true);
  fail();
  setError.mockClear(); setSelected.mockClear(); setMode.mockClear();
  await render('one', undefined, 'track', items, false);
  expect(setSelected).toHaveBeenLastCalledWith('two');
  expect(setMode).toHaveBeenLastCalledWith('track');
  expect(setError).toHaveBeenLastCalledWith('');
});
