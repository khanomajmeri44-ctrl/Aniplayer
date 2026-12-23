import { describe, expect, it } from 'vitest';
import { OriginalPackagingSelection, slowNativeRecovery } from './nativeBufferRecovery';

const supported = { codec_name: 'h264', pix_fmt: 'yuv420p', audio_codec: 'aac', height: 1080 };
const initial = { waitedMs: 4000, firstFrame: false, mode: 'manual' as const, activeSource: false,
  preparing: false, ahead: 0, guest: false, burn: false, source: supported, qualityHeight: 1080, fallbackProfile: 'p480' };
describe('slow native source recovery', () => {
  it('preserves original video and selected mode when packaging can help', () => {
    expect(slowNativeRecovery(initial)).toEqual({ kind: 'original-hls' });
    expect(slowNativeRecovery({ ...initial, firstFrame: true })).toEqual({ kind: 'original-hls' });
  });
  it('preserves the old automatic fallback for unsupported originals', () => {
    expect(slowNativeRecovery({ ...initial, mode: 'auto', source: { ...supported, audio_codec: 'flac' } })).toEqual({ kind: 'profile', profile: 'p480' });
  });
  it('preserves the existing automatic first-frame fallback for supported originals too', () => {
    expect(slowNativeRecovery({ ...initial, mode: 'auto' })).toEqual({ kind: 'profile', profile: 'p480' });
    expect(slowNativeRecovery({ ...initial, mode: 'auto', firstFrame: true })).toBeNull();
  });
  it.each([{ waitedMs: 3999 }, { activeSource: true }, { preparing: true }, { ahead: 3 }, { guest: true }, { burn: true }])('does not interrupt healthy or owned playback: %s', change => {
    expect(slowNativeRecovery({ ...initial, ...change })).toBeNull();
  });
  it('never substitutes an original for a manually selected lower resolution', () => {
    expect(slowNativeRecovery({ ...initial, qualityHeight: 720 })).toBeNull();
  });
  it('does not repeatedly encode an unsupported manual/original source', () => {
    expect(slowNativeRecovery({ ...initial, source: { ...supported, pix_fmt: 'yuv420p10le' } })).toBeNull();
    expect(slowNativeRecovery({ ...initial, mode: 'original', source: undefined })).toBeNull();
  });
});

it('retains original packaging across pending seek and recovery, clearing only explicit transformations or media changes', () => {
  const owner = new OriginalPackagingSelection();
  const original = { media: '7:1:0', height: 1080, sourceHeight: 1080, profile: null, burn: null };
  expect(owner.select({ ...original, requested: 'original-hls' })).toBe('original-hls');
  expect(owner.select({ ...original, profile: undefined })).toBe('original-hls');
  expect(owner.select(original)).toBe('original-hls');
  expect(owner.select({ ...original, burn: 'subtitle' })).toBeUndefined();
  expect(owner.select({ ...original, requested: 'original-hls' })).toBe('original-hls');
  expect(owner.select({ ...original, profile: 'p720' })).toBeUndefined();
  owner.select({ ...original, requested: 'original-hls' });
  expect(owner.select({ ...original, height: 720 })).toBeUndefined();
  owner.select({ ...original, requested: 'original-hls' });
  expect(owner.select({ ...original, media: '7:2:0' })).toBeUndefined();
  owner.select({ ...original, requested: 'original-hls' }); owner.clear();
  expect(owner.select(original)).toBeUndefined();
});
