import { test } from "node:test";
import assert from "node:assert/strict";
import { advancingPair } from "./uiActions.mjs";

test("close positions without frames or while paused are not convergence", () => {
  const before = { host: { absoluteTime: 10, decodedFrames: 300, paused: false }, guest: { absoluteTime: 9, decodedFrames: 270, paused: false } };
  assert.equal(advancingPair(before, before), false);
  const after = { host: { absoluteTime: 11, decodedFrames: 330, paused: false }, guest: { absoluteTime: 10, decodedFrames: 300, paused: true } };
  assert.equal(advancingPair(before, after), false);
  after.guest.paused = false;
  assert.equal(advancingPair(before, after), true);
  after.guest.seeking = true;
  assert.equal(advancingPair(before, after), false);
});
