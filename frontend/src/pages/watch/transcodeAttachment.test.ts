import { describe, expect, it } from 'vitest';
import { transcodeAttachment } from './transcodeAttachment';
import type { TranscodeStatus } from './videoTypes';

describe('authoritative transcode attachment', () => {
  const fallback = { profile: { id: 'p720', height: 720 }, measured: { status: 'unmeasured' } };
  it.each([
    { quality: fallback, sourceHeight: 1080, want: 'p720' },
    { quality: { ...fallback, height: 1080 }, sourceHeight: 1080, want: 'p720' },
    { quality: { ...fallback, height: 360 }, sourceHeight: 1080, want: 'auto' },
    { quality: { ...fallback, height: 2160 }, sourceHeight: 1080, want: 'auto' },
    { quality: { ...fallback, height: '720' }, sourceHeight: 1080, want: 'auto' },
    { quality: { profile: { id: 'p1080', height: 1080 } }, sourceHeight: 1080, want: 'p1080' },
    { quality: { profile: { id: 'p480', height: 480 } }, sourceHeight: 480, want: 'p480' },
    { quality: { profile: { id: 'p360', height: 360 } }, sourceHeight: 1080, want: 'auto' },
    { quality: { profile: { id: 'p480', height: 480 } }, sourceHeight: 0, want: 'auto' },
    { quality: { profile: { id: 'p1080', height: 1080 } }, sourceHeight: 720, want: 'auto' },
    { quality: { ...fallback, profile: { id: 'p720', height: 360 } }, sourceHeight: 1080, want: 'auto' },
    { quality: { ...fallback, profile: { id: 'unknown', height: 720 } }, sourceHeight: 1080, want: 'auto' },
    { quality: { ...fallback, profile: { id: 'p720' } }, sourceHeight: 1080, want: 'auto' },
    { quality: { ...fallback, measured: { status: 'measured' } }, sourceHeight: 1080, want: 'auto' },
    { quality: { ...fallback, measured: null }, sourceHeight: 1080, want: 'auto' },
    { quality: { ...fallback, multi_variant: [{ id: 'p720' }] }, sourceHeight: 1080, want: 'auto' },
    { quality: { ...fallback, multi_variant: {} }, sourceHeight: 1080, want: 'auto' },
    { quality: undefined, sourceHeight: 1080, want: 'auto' },
  ])('accepts only a consistent bounded fixed fallback: $want $quality', ({ quality, sourceHeight, want }) => {
    expect(transcodeAttachment({ requestedProfile: 'auto', quality, sourceHeight, attempt: 7 }).profileId).toBe(want);
  });
  it('binds the fallback to the final source height and current attempt without claiming measured evidence', () => {
    expect(transcodeAttachment({ requestedProfile: 'auto', sourceHeight: 1080, attempt: 8,
      quality: { profile: { id: 'p480', height: 480 }, source_height: 480, measured: { status: 'unmeasured' } } }))
      .toEqual({ profileId: 'p480', attempt: 8, measuredRecipe: undefined });
  });
  it.each(['p1080', 'p360', null])('does not rewrite an explicit profile or original packaging: %s', requestedProfile => {
    expect(transcodeAttachment({ requestedProfile, quality: fallback, sourceHeight: 1080, attempt: 2 }).profileId).toBe(requestedProfile);
  });
  it('retains actual measured master evidence for its existing validator', () => {
    const quality: TranscodeStatus['quality'] = { measured: { status: 'measured', recipe_id: 'actual-response' } };
    expect(transcodeAttachment({ requestedProfile: 'auto', quality, sourceHeight: 1080, attempt: 3 }))
      .toEqual({ profileId: 'auto', attempt: 3, measuredRecipe: quality.measured });
  });
});


it('binds the native-height policy only from the owned auto response', () => {
  const quality = { source_height_adaptive: true, source_height: 2160,
    multi_variant: [{ height: 2160 }, { height: 1080 }] };
  expect(transcodeAttachment({ requestedProfile: 'auto', sourceHeight: 1080, attempt: 8, quality }))
    .toEqual({ profileId: 'auto', attempt: 8, sourceHeightAdaptive: 2160 });
  expect(transcodeAttachment({ requestedProfile: 'p720', sourceHeight: 1080, attempt: 8, quality }))
    .not.toHaveProperty('sourceHeightAdaptive');
});
