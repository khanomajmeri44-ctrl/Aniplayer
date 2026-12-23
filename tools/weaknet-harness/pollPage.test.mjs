import { test } from "node:test";
import assert from "node:assert/strict";
import { pollPage } from "./pollPage.mjs";
test("polls a false predicate until true without using waitForFunction", async () => {
  let count = 0;
  const page = { evaluate: async (fn, arg) => fn({ ...arg, count: ++count }), waitForFunction: () => { throw new Error("must not invoke CSP-sensitive poller"); } };
  assert.equal(await pollPage(page, ({ count, target }) => count >= target, { target: 3 }, { interval: 1 }), true);
  assert.equal(count, 3);
});
test("times out false predicates and preserves actual evaluation failures", async () => {
  await assert.rejects(pollPage({ evaluate: async () => false }, () => false, null, { timeout: 0 }), /not satisfied/);
  await assert.rejects(pollPage({ evaluate: async () => { throw new Error("page closed"); } }, () => false), /page closed/);
});
