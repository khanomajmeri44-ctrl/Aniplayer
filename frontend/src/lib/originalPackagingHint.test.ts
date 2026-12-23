import { describe, expect, it } from 'vitest';
import { forgetOriginalPackaging, hintedOriginalPackaging, rememberOriginalPackaging, rememberAdvancingOriginalPackaging, startupOriginalPackaging, type PackagingMedia } from './originalPackagingHint';

const media: PackagingMedia = { account: 'fixture-user', bangumiId: 7, episode: 3, file: 0,
  source: { source_id: 'media-file-11', size: 1234, height: 1080, codec_name: 'h264', pix_fmt: 'yuv420p', audio_codec: 'aac' } };
function storage() { const values = new Map<string, string>(); return { values, getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => { values.set(key, value); } }; }

describe('original packaging evidence across page opens', () => {
  it('does not change watch room startup or record a speculative/native source', () => {
    const store = storage();
    rememberAdvancingOriginalPackaging(media, false, true, store);
    rememberAdvancingOriginalPackaging(media, true, false, store);
    rememberAdvancingOriginalPackaging({ ...media, source: undefined }, true, true, store);
    expect(store.values.size).toBe(0);
    rememberAdvancingOriginalPackaging(media, true, true, store);
    expect(startupOriginalPackaging({ media, mode: 'manual', burn: false, room: false }, store)).toBe('original-hls');
    expect(startupOriginalPackaging({ media, mode: 'manual', burn: false, room: true }, store)).toBeUndefined();
  });
  it('ignores corrupt or foreign storage schema', () => {
    const store = storage(); rememberOriginalPackaging(media, store, 100);
    const key = [...store.values.keys()][0];
    for (const value of ['{', '{}', 'null', '[null,{},"foreign"]', '[' + ' '.repeat(66000) + ']']) {
      store.setItem(key, value); expect(hintedOriginalPackaging(media, 'manual', false, store, 101)).toBeUndefined();
    }
  });
  it('starts a previously advancing original copy directly while preserving manual/original modes', () => {
    const store = storage(); expect(hintedOriginalPackaging(media, 'manual', false, store, 100)).toBeUndefined();
    rememberOriginalPackaging(media, store, 100);
    expect(hintedOriginalPackaging(media, 'manual', false, store, 101)).toBe('original-hls');
    expect(hintedOriginalPackaging(media, 'original', false, store, 101)).toBe('original-hls');
  });
  it('never changes Auto, data saver, burnt subtitles or an incompatible original', () => {
    const store = storage(); rememberOriginalPackaging(media, store, 100);
    for (const mode of ['auto', 'data-saver'] as const) expect(hintedOriginalPackaging(media, mode, false, store, 101)).toBeUndefined();
    expect(hintedOriginalPackaging(media, 'manual', true, store, 101)).toBeUndefined();
    for (const change of [{ codec_name: 'hevc' }, { pix_fmt: 'yuv420p10le' }, { audio_codec: 'dts' }, { height: 0 }]) {
      expect(hintedOriginalPackaging({ ...media, source: { ...media.source, ...change } }, 'manual', false, store, 101)).toBeUndefined();
    }
  });
  it('isolates account, episode, file, source identity, size and resolution', () => {
    const store = storage(); rememberOriginalPackaging(media, store, 100);
    for (const changed of [{ ...media, account: 'other' }, { ...media, episode: 4 }, { ...media, file: 1 },
      { ...media, source: { ...media.source, source_id: 'replacement' } }, { ...media, source: { ...media.source, size: 4321 } },
      { ...media, source: { ...media.source, height: 720 } }]) expect(hintedOriginalPackaging(changed, 'manual', false, store, 101)).toBeUndefined();
  });
  it('expires, rejects future timestamps and forgets failed hints', () => {
    const store = storage(); rememberOriginalPackaging(media, store, 100);
    expect(hintedOriginalPackaging(media, 'manual', false, store, 99)).toBeUndefined();
    expect(hintedOriginalPackaging(media, 'manual', false, store, 100 + 86400001)).toBeUndefined();
    forgetOriginalPackaging(media, store); expect(hintedOriginalPackaging(media, 'manual', false, store, 101)).toBeUndefined();
  });
  it('ignores unknown source identity and storage failure without failing playback', () => {
    const store = storage(); const unknown = { ...media, source: { ...media.source, source_id: undefined } };
    rememberOriginalPackaging(unknown, store, 100); expect(store.values.size).toBe(0);
    const broken = { getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('full'); } };
    expect(() => rememberOriginalPackaging(media, broken, 100)).not.toThrow();
    expect(() => forgetOriginalPackaging(media, broken)).not.toThrow();
    expect(hintedOriginalPackaging(media, 'manual', false, broken, 101)).toBeUndefined();
  });
  it('retains at most 32 recent media records', () => {
    const store = storage(); for (let episode = 1; episode <= 40; episode++) rememberOriginalPackaging({ ...media, episode }, store, 100 + episode);
    expect(hintedOriginalPackaging({ ...media, episode: 1 }, 'manual', false, store, 141)).toBeUndefined();
    expect(hintedOriginalPackaging({ ...media, episode: 40 }, 'manual', false, store, 141)).toBe('original-hls');
    expect([...store.values.values()].join('').length).toBeLessThan(16000);
  });
});

it('separates special and regular packaging hints even with identical source metadata', () => {
  const store = storage();
  rememberOriginalPackaging(media, store);
  expect(hintedOriginalPackaging({ ...media, kind: 'sp' }, 'original', false, store)).toBeUndefined();
  expect(hintedOriginalPackaging({ ...media, kind: 'tv' }, 'original', false, store)).toBe('original-hls');
});
