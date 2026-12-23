import { test } from "node:test";
import assert from "node:assert/strict";
import { isSubtitleCatalog, isVideoMetadata } from "./requestMatchers.mjs";
test("catalog interception never captures native VTT requests", () => {
  assert.equal(isSubtitleCatalog(new URL("http://localhost/api/subtitles?episode=2")), true);
  assert.equal(isSubtitleCatalog(new URL("http://localhost/api/subtitles/vtt?episode=2")), false);
  assert.equal(isSubtitleCatalog(new URL("http://localhost/api/subtitles/upload")), false);
});
test("metadata interception is limited to the metadata endpoint", () => {
  assert.equal(isVideoMetadata(new URL("http://localhost/api/video/meta?episode=4")), true);
  assert.equal(isVideoMetadata(new URL("http://localhost/api/video?episode=4")), false);
});
