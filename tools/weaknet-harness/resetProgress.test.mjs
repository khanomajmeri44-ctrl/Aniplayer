import { test } from "node:test";
import assert from "node:assert/strict";
import { resetProgress } from "./resetProgress.mjs";
const session = { base: "http://localhost", cookie: "synthetic", items: [{ id: 1 }] };
test("resets and reads back each episode before a new browser context", async () => {
  const calls = [];
  const result = await resetProgress(session, 3, async (url, init) => {
    calls.push({ url, init });
    return new Response(JSON.stringify(calls.length === 1 ? { ok: true } : { item: { position: 0 } }));
  });
  assert.equal(result.confirmed, true);
  assert.equal(JSON.parse(calls[0].init.body).episode, 3);
  assert.equal(typeof JSON.parse(calls[0].init.body).revision, "number");
  assert.match(calls[1].url, /episode=3/);
});
test("rejects stale writes and unconfirmed readback instead of testing resumed content", async () => {
  await assert.rejects(resetProgress(session, 1, async () => new Response('{"conflict":"stale"}')), /rejected/);
  await assert.rejects(resetProgress(session, 1, async () => new Response('{"item":{"position":131}}')), /not confirmed/);
});
