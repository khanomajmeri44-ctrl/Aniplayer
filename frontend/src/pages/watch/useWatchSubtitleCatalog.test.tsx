// @vitest-environment happy-dom
import { act, useEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import { useWatchSubtitleCatalog } from './useWatchSubtitleCatalog';

afterEach(() => vi.unstubAllGlobals());
it('shares the latest revision with startup defaults and rejects a superseded late auto-selection', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const fresh = { id: 'primary', language: '简体', role: 'primary' as const, render_mode: 'track' as const };
  vi.stubGlobal('fetch', () => Promise.resolve(new Response(JSON.stringify({ subtitles: [fresh] }), { headers: { 'Content-Type': 'application/json' } })));
  let catalog!: ReturnType<typeof useWatchSubtitleCatalog>;
  function Fixture() { const current = useWatchSubtitleCatalog('one', 1, 1, 0); useEffect(() => { catalog = current; }); return null; }
  const root = createRoot(document.createElement('div'));
  await act(async () => { root.render(<Fixture />); await Promise.resolve(); });
  let startup!: ReturnType<typeof catalog.beginStartup>;
  await act(async () => { startup = catalog.beginStartup(); await catalog.refresh(); });
  const old = [{ id: 'old-burn', language: '简体', render_mode: 'burn' as const }];
  await act(async () => {
    expect(startup.late(old, false)).toBeNull();
    expect(startup.initial(old, '', null)).toEqual({ id: 'primary', renderMode: 'track' });
    expect(startup.initial(old, '', { id: null, renderMode: 'track' })).toEqual({ id: null, renderMode: 'track' });
    expect(startup.initial(old, '', { id: 'explicit', renderMode: 'burn' })).toEqual({ id: 'explicit', renderMode: 'burn' });
    await Promise.resolve();
  });
  expect(catalog.items).toEqual([fresh]);
  await act(async () => { root.unmount(); await Promise.resolve(); });
});
