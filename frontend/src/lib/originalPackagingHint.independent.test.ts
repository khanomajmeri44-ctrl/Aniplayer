import { beforeEach, describe, expect, it } from 'vitest';
import {
  forgetOriginalPackaging,
  hintedOriginalPackaging,
  rememberAdvancingOriginalPackaging,
  rememberOriginalPackaging,
  startupOriginalPackaging,
  type PackagingMedia,
} from './originalPackagingHint';

// Independent black-box tests for the original-packaging startup hint
// (b3969662). Written from the module's documented contract: remember a
// successful original-HLS startup for 24h per exact media identity; hints
// only apply to manual/original modes without burn and never in watch rooms;
// storage failures must never break playback.

function media(overrides: Partial<PackagingMedia['source']> = {}): PackagingMedia {
  return {
    account: 'alice',
    bangumiId: 42,
    episode: 7,
    file: 1,
    source: { source_id: 'src-1', size: 1234, height: 1080, codec_name: 'h264', pix_fmt: 'yuv420p', audio_codec: 'aac', ...overrides },
  };
}

class MemoryStorage {
  map = new Map<string, string>();
  getItem(key: string) { return this.map.get(key) ?? null; }
  setItem(key: string, value: string) { this.map.set(key, value); }
}

describe('original packaging hint (independent)', () => {
  let store: MemoryStorage;
  beforeEach(() => { store = new MemoryStorage(); });

  it('round-trips a hint within the TTL window', () => {
    const item = media();
    rememberOriginalPackaging(item, store, 1_000_000);
    expect(hintedOriginalPackaging(item, 'manual', false, store, 1_000_000 + 3_600_000)).toBe('original-hls');
  });

  it('expires the hint after 24 hours', () => {
    const item = media();
    rememberOriginalPackaging(item, store, 1_000_000);
    expect(hintedOriginalPackaging(item, 'manual', false, store, 1_000_000 + 24 * 3600 * 1000 + 1)).toBeUndefined();
  });

  it('ignores hints for burn subtitles, other modes and rooms', () => {
    const item = media();
    rememberOriginalPackaging(item, store, 1_000_000);
    expect(hintedOriginalPackaging(item, 'manual', true, store, 1_000_000)).toBeUndefined();
    expect(hintedOriginalPackaging(item, 'auto', false, store, 1_000_000)).toBeUndefined();
    expect(startupOriginalPackaging({ media: item, mode: 'original', burn: false, room: true }, store, 1_000_000)).toBeUndefined();
    expect(startupOriginalPackaging({ media: item, mode: 'original', burn: false, room: false }, store, 1_000_000)).toBe('original-hls');
  });

  it('changes identity when the file identity changes', () => {
    rememberOriginalPackaging(media(), store, 1_000_000);
    const other = media({ source_id: 'src-2' });
    expect(hintedOriginalPackaging(other, 'manual', false, store, 1_000_000)).toBeUndefined();
    const bigger = media({ size: 9999 });
    expect(hintedOriginalPackaging(bigger, 'manual', false, store, 1_000_000)).toBeUndefined();
  });

  it('rejects non-original codecs without remembering anything', () => {
    rememberOriginalPackaging(media({ codec_name: 'hevc' }), store, 1_000_000);
    rememberOriginalPackaging(media({ height: 0 }), store, 1_000_000);
    expect(store.map.size).toBe(0);
    expect(hintedOriginalPackaging(media(), 'manual', false, store, 1_000_000)).toBeUndefined();
  });

  it('advancing wrapper remembers only selected HLS startups', () => {
    rememberAdvancingOriginalPackaging(media(), true, true, store);
    expect(hintedOriginalPackaging(media(), 'manual', false, store)).toBe('original-hls');
    const store2 = new MemoryStorage();
    rememberAdvancingOriginalPackaging(media(), false, true, store2);
    rememberAdvancingOriginalPackaging(media(), true, false, store2);
    rememberAdvancingOriginalPackaging({ ...media(), source: undefined }, true, true, store2);
    expect(store2.map.size).toBe(0);
  });

  it('forgets a specific identity and keeps others', () => {
    const a = media();
    const b = media({ source_id: 'src-b' });
    rememberOriginalPackaging(a, store, 1_000_000);
    rememberOriginalPackaging(b, store, 1_000_001);
    forgetOriginalPackaging(a, store);
    expect(hintedOriginalPackaging(a, 'manual', false, store, 1_000_002)).toBeUndefined();
    expect(hintedOriginalPackaging(b, 'manual', false, store, 1_000_002)).toBe('original-hls');
  });

  it('survives corrupt storage content without throwing (documented: hints stay off)', () => {
    store.setItem('aniplayer:original-packaging-v1', 'not-json{{{');
    expect(() => rememberOriginalPackaging(media(), store, 1_000_000)).not.toThrow();
    // By design a corrupt store never breaks playback; the module keeps the
    // normal native startup instead of repairing the key.
    expect(hintedOriginalPackaging(media(), 'manual', false, store, 1_000_000)).toBeUndefined();
  });

  it('caps stored history and drops stale entries', () => {
    for (let index = 0; index < 40; index += 1) {
      rememberOriginalPackaging(media({ source_id: `src-${index}` }), store, 1_000_000 + index);
    }
    const raw = JSON.parse(store.getItem('aniplayer:original-packaging-v1') ?? '[]') as unknown[];
    expect(raw.length).toBeLessThanOrEqual(32);
    // The first-remembered identity was evicted by the cap.
    expect(hintedOriginalPackaging(media({ source_id: 'src-0' }), 'manual', false, store, 1_000_999)).toBeUndefined();
    expect(hintedOriginalPackaging(media({ source_id: 'src-39' }), 'manual', false, store, 1_000_999)).toBe('original-hls');
  });
});
