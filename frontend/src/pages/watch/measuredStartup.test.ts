import { describe, expect, it } from 'vitest';
import { preferAdaptiveStartup, type MeasuredStartupInput } from './measuredStartup';

const recipe = { status: 'measured', recipe_id: 'a'.repeat(64), metric: 'xpsnr-luma-7.1.5',
  comparison: 'sampled-content', render_basis: 'source', budget_basis: 'delivered-kbps', source_height: 1080,
  coverage: [[0, 3]], renditions: [
    { id: 'cheaper', height: 1080, measured_kbps: 1200, quality: 38, playlist: 'stream_cheaper.m3u8' },
    { id: 'better', height: 720, measured_kbps: 1800, quality: 43, playlist: 'stream_better.m3u8' }] };
const meta = { title: 'Episode', episode: 1, file: { index: 0, size: 100, height: 1080 },
  playback_profiles: { ladder: [], encode_policy: 'fixture', multi_variant_available: true, measured_recipe: recipe } };
const input: MeasuredStartupInput = { meta, mode: 'auto', room: false, burn: false };

describe('measured auto startup routing eligibility', () => {
  it('uses valid comparable candidates regardless of which resolution has better quality', () => {
    expect(preferAdaptiveStartup(input)).toBe(true);
    expect(preferAdaptiveStartup({ ...input, meta: { ...meta, playback_profiles: { ...meta.playback_profiles,
      measured_recipe: { ...recipe, renditions: [...recipe.renditions].reverse() } } } })).toBe(true);
  });
  it.each(['manual', 'original', 'data-saver'] as const)('keeps %s mode semantics', mode => {
    expect(preferAdaptiveStartup({ ...input, mode })).toBe(false);
  });
  it.each([{ room: true }, { burn: true }])('does not apply source routing proof to rooms/burn: %j', flags => {
    expect(preferAdaptiveStartup({ ...input, ...flags })).toBe(false);
  });
  it('requires availability and source height to agree with the measured proof', () => {
    expect(preferAdaptiveStartup({ ...input, meta: { ...meta, playback_profiles: undefined } })).toBe(false);
    expect(preferAdaptiveStartup({ ...input, meta: { ...meta, playback_profiles: { ...meta.playback_profiles, multi_variant_available: false } } })).toBe(false);
    expect(preferAdaptiveStartup({ ...input, meta: { ...meta, file: { ...meta.file, height: 720 } } })).toBe(false);
    expect(preferAdaptiveStartup({ ...input, meta: { ...meta, file: { ...meta.file, height: undefined } } })).toBe(false);
  });
  it.each([undefined, null, { status: 'unmeasured' }, { ...recipe, metric: 'vmaf' },
    { ...recipe, render_basis: 'burn' }, { ...recipe, renditions: [] }])('rejects missing or incomparable measurements: %j', measured_recipe => {
    expect(preferAdaptiveStartup({ ...input, meta: { ...meta, playback_profiles: { ...meta.playback_profiles, measured_recipe } } })).toBe(false);
  });
});


it('opens the source-height master even without measured scores', () => {
  const cropped: MeasuredStartupInput = { ...input, meta: { ...meta,
    file: { ...meta.file, height: 576 }, playback_profiles: { ...meta.playback_profiles,
      measured_recipe: { status: 'unmeasured' }, source_height_adaptive: [576, 576] } } };
  expect(preferAdaptiveStartup(cropped)).toBe(true);
  expect(preferAdaptiveStartup({ ...cropped, burn: true })).toBe(false);
});
