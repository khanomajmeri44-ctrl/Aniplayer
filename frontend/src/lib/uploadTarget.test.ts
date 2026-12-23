import { describe, expect, it } from "vitest";
import type { EpisodeStatus } from "../types";
import { localUploadTarget } from "./uploadTarget";

describe("localUploadTarget", () => {
  it("uses the current qB task before an RSS replacement source", () => {
    const episode: EpisodeStatus = {
      episode: 4,
      status: "downloading",
      primary_qb_hash: "A".repeat(40),
      upload_target_hint: "/downloads/episode-04.mkv",
      upload_expected_size: 123,
      retry_source_url: "https://mikanani.me/example.torrent",
    };

    const target = localUploadTarget(21, episode, "episode-04.mkv", 123);

    expect(target.endpoint).toBe("/api/upload");
    expect(target.preflight).toMatchObject({ mode: "hash", hash: "a".repeat(40) });
    expect(target.query.get("hash")).toBe("a".repeat(40));
    expect(target.query.has("source_url")).toBe(false);
  });

  it("falls back to a valid hash from the qB task list", () => {
    const episode: EpisodeStatus = {
      episode: 1,
      status: "downloading",
      qb_tasks: [{
        hash: "b".repeat(40),
        name: "Episode 01",
        state: "queuedDL",
        size: 456,
        content_path: "/downloads/episode-01.mkv",
      }],
    };

    const target = localUploadTarget(30, episode, "episode-01.mkv", 456);

    expect(target.endpoint).toBe("/api/upload");
    expect(target.query.get("hash")).toBe("b".repeat(40));
  });

  it("uses AB torrent metadata when qB is still waiting for metadata", () => {
    const episode: EpisodeStatus = {
      episode: 1,
      status: "downloading",
      primary_qb_hash: "d".repeat(40),
      upload_expected_size: 0,
      upload_target_hint: "",
      torrent_links: [{
        torrent_id: 424,
        hash: "d".repeat(40),
        url: "https://mikanani.me/source.torrent",
      }],
      qb_tasks: [{ hash: "d".repeat(40), state: "metaDL", size: 0, content_path: "" }],
    };

    const target = localUploadTarget(30, episode, "truncated-name.mkv", 456);

    expect(target.endpoint).toBe("/api/upload-source");
    expect(target.preflight).toMatchObject({ mode: "source", torrent_id: 424 });
    expect(target.query.get("torrent_id")).toBe("424");
    expect(target.query.has("hash")).toBe(false);
  });

  it("uses the validated RSS source only when no qB task exists", () => {
    const episode: EpisodeStatus = {
      episode: 3,
      status: "missing",
      retry_source_url: "https://mikanani.me/example.torrent",
      retry_source_hash: "c".repeat(40),
    };

    const target = localUploadTarget(9, episode, "episode-03.mkv", 789);

    expect(target.endpoint).toBe("/api/upload-source");
    expect(target.preflight).toMatchObject({
      mode: "source",
      bangumi_id: 9,
      source_hash: "c".repeat(40),
    });
    expect(target.query.get("bangumi_id")).toBe("9");
  });
});
