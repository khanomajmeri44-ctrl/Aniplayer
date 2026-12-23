import { expect, it } from "vitest";
import { imageVariant } from "./imageVariant";

it("preserves nested remote URL and proxy purpose while replacing an old size", () => {
  const original = "/api/v1/media/image?purpose=bangumi&url=https%3A%2F%2Flain.bgm.tv%2Fa.jpg%3Fv%3D2%26x%3D3&size=768";
  const value = new URL(imageVariant(original, 192)!, "https://aniplayer.invalid");
  expect(value.pathname).toBe("/api/v1/media/image");
  expect(value.searchParams.getAll("size")).toEqual(["192"]);
  expect(value.searchParams.get("purpose")).toBe("bangumi");
  expect(value.searchParams.get("url")).toBe("https://lain.bgm.tv/a.jpg?v=2&x=3");
});
it("retains local fallbacks, direct remote URLs and unrelated routes", () => {
  for (const url of [undefined, "/static/app-icon-192.png", "https://lain.bgm.tv/portrait.jpg", "/api/v1/bgm/img?url=x"]) {
    expect(imageVariant(url, 192)).toBe(url);
  }
});
