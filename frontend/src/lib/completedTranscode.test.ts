import { expect, it } from 'vitest';
import { completedTranscodeEnd } from './completedTranscode';

const final = { status: 'ready', ready: true, transcoded_until: 1419.92,
  source: { start_time: 1416, duration: 1420.44 } };
it('uses the final playable end without mutating source metadata', () => {
  expect(completedTranscodeEnd(final)).toBe(1419.92);
  expect(final.source.duration).toBe(1420.44);
});
it.each(['running', 'queued', 'failed', 'stopped', 'stopping', 'idle', undefined])(
  'does not infer EOF from ready=true for status %s', status => {
    expect(completedTranscodeEnd({ ...final, status })).toBeUndefined();
  });
it.each([
  { ready: false }, { transcoded_until: undefined }, { transcoded_until: NaN },
  { transcoded_until: Infinity }, { transcoded_until: 1416 }, { transcoded_until: 1421 },
  { transcoded_until: 1418 }, { source: { start_time: -1, duration: 1420.44 } },
  { source: { start_time: 1416, duration: Infinity } }, { source: { start_time: NaN, duration: 1420.44 } },
  { source: undefined },
])('rejects missing, nonfinite, unusable or materially truncated final output: %j', patch => {
  expect(completedTranscodeEnd({ ...final, ...patch })).toBeUndefined();
});
it('accepts up to two seconds of final alignment difference', () => {
  expect(completedTranscodeEnd({ ...final, transcoded_until: 1418.44 })).toBe(1418.44);
  expect(completedTranscodeEnd({ ...final, transcoded_until: 1418.439 })).toBeUndefined();
});

it("accepts sub-frame mux padding at the episode end", () => {
  expect(completedTranscodeEnd({ ...final, transcoded_until: 1423.44,
    source: { start_time: 1294, duration: 1423.429 } })).toBe(1423.429);
});
