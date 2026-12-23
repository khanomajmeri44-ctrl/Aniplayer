import { describe, expect, it } from "vitest";
import { isEpisodeWatched } from "./DetailPage";

describe("isEpisodeWatched", () => {
  it("marks completed progress as watched regardless of ratio", () => {
    expect(isEpisodeWatched({ position: 100, duration: 1000, completed: true })).toBe(true);
  });

  it("uses the 85% ratio rule consistent with the bangumi watched mark", () => {
    expect(isEpisodeWatched({ position: 860, duration: 1000, completed: false })).toBe(true);
    expect(isEpisodeWatched({ position: 850, duration: 1000, completed: false })).toBe(true);
    expect(isEpisodeWatched({ position: 500, duration: 1000, completed: false })).toBe(false);
  });

  it("needs a positive duration and stays false without progress", () => {
    expect(isEpisodeWatched({ position: 0, duration: 0, completed: false })).toBe(false);
    expect(isEpisodeWatched({ position: 0, duration: 1000, completed: false })).toBe(false);
    expect(isEpisodeWatched(undefined)).toBe(false);
  });
});
