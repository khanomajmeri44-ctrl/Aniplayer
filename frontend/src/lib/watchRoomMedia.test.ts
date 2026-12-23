import { expect, it } from "vitest";
import { nextEpisodeAfter } from "./playerLayout";
import { roomJoinHref, roomMatches, roomMedia } from "./watchRoomMedia";
import { watchPlaybackHref } from "./watchPlaybackHref";

it("keeps room joining host-driven and retains kind across mixed lists", () => {
  const episodes = [
    { episode: 1, playable: true },
    { episode: 1, playable: true, kind: "sp" },
    { episode: 2, playable: true },
    { episode: 3, playable: true, kind: "sp" },
  ];
  expect(nextEpisodeAfter(episodes, 1, "tv")).toEqual(episodes[2]);
  expect(nextEpisodeAfter(episodes, 1, "sp")).toEqual(episodes[3]);
  expect(nextEpisodeAfter(episodes, 2, "tv")).toBeUndefined();
  const room = { id: "a&b", bangumi_id: 7, episode: 2.5, file: 3 };
  expect(roomMatches(room, 7, 2.5, 3, "tv")).toBe(true);
  expect(roomMatches(room, 7, 2.5, 3, "sp")).toBe(false);
  expect(roomJoinHref(room)).toBe("/watch?bangumi_id=7&episode=2.5&file=3&room=a%26b");
  expect(roomJoinHref({ ...room, episode_kind: "sp" })).toBe("/watch?bangumi_id=7&episode=2.5&file=3&kind=sp&room=a%26b");
  expect(watchPlaybackHref(7, 2.5, 3, "sp", room.id)).toContain("&kind=sp&autoplay=1&room=a%26b");
  expect(roomMedia(7, 2.5, 3, "tv")).toEqual([7, 2.5, 3]);
  expect(roomMedia(7, 2.5, 3, "sp")).toEqual([7, 2.5, 3, "sp"]);
});
