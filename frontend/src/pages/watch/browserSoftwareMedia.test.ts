import { expect, it } from "vitest";
import { selectSoftwareMediaOutput, sourceSize } from "./browserSoftwareMedia";

it("accepts the exact range probe response including large media lengths", () => {
  expect(sourceSize("bytes 0-0/1405714607")).toBe(1_405_714_607);
});

it.each([null, "bytes 0-31/40", "bytes 0-0/*", "bytes 0-0/0", "bytes 0-0/9007199254740993"])(
  "rejects an unusable content range %s",
  value => expect(sourceSize(value)).toBeNull(),
);

it("selects an output the browser can actually play", () => {
  expect(selectSoftwareMediaOutput(() => true)).toBe("mp4");
  expect(selectSoftwareMediaOutput(mime => mime.startsWith("video/webm"))).toBe("webm");
  expect(selectSoftwareMediaOutput(() => false)).toBeNull();
});
