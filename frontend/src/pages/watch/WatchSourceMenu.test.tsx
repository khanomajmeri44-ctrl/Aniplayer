// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { WatchSourceMenu } from "./WatchSourceMenu";
import type { VideoSource } from "./videoTypes";

async function settle(action: () => void) {
  await act(async () => {
    action();
    await Promise.resolve();
  });
}

it("uses the actual filenames to distinguish sources from the same subscription", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div");
  const root = createRoot(host);
  const onSource = vi.fn();
  const renderSourceList = (files: VideoSource[], guest = false) => (
    <WatchSourceMenu meta={{ title: "第 9 集", episode: 9, file: { index: 0, size: 42 }, files }}
      file={0} stream={null} guest={guest} loading={false} open
      onOpen={() => {}} onSource={onSource} onAudio={() => {}} />
  );
  const sources: VideoSource[] = [
    { index: 0, name: "Example - EP09 [TV版].mkv", source_id: "tv", source_label: "AniPlayer 订阅", size: 671 * 1024 ** 2 },
    { index: 1, name: "Example - EP09 [无修版].mkv", source_id: "uncut", source_label: "AniPlayer 订阅", size: 733 * 1024 ** 2 },
    { index: 2, source_id: "older-response", source_label: "本地媒体目录", size: 42 },
  ];
  try {
    await settle(() => root.render(renderSourceList(sources)));
    const rows = Array.from(host.querySelectorAll<HTMLButtonElement>(".video-source-list button"));
    expect(rows.map((row) => row.querySelector("b")?.textContent)).toEqual(
      sources.map((source) => source.name ?? source.source_label),
    );
    expect(rows[0].classList.contains("selected")).toBe(true);
    expect(rows[1].querySelector("small")?.textContent).toBe("AniPlayer 订阅 · 733 MB");
    await settle(() => rows[1].click());
    expect(onSource).toHaveBeenCalledWith(sources[1]);

    await settle(() => root.render(renderSourceList(sources, true)));
    expect(rows.every((row) => row.disabled)).toBe(true);
  } finally {
    await settle(() => root.unmount());
  }
});

it("labels multi-version copies and keeps single-copy rows unchanged", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div");
  const root = createRoot(host);
  const sources: VideoSource[] = [
    { index: 0, name: "Gekijouban Sora no Otoshimono [Hi10p].mkv", source_id: "media-file-5118", source_label: "主媒体目录", size: 3651094479 },
    { index: 1, name: "Gekijouban Sora no Otoshimono [Hi10p].mkv", source_id: "media-file-4495", source_label: "主媒体目录", size: 767510479, copy_label: "劇場版 そらのおとしもの 時計じかけの哀女神" },
  ];
  try {
    await act(async () => {
      root.render(<WatchSourceMenu meta={{ title: "剧场版", episode: 1, file: { index: 0, size: 3651094479 }, files: sources }}
        file={0} stream={null} guest={false} loading={false} open onOpen={() => {}} onSource={() => {}} onAudio={() => {}} />);
      await Promise.resolve();
    });
    const rows = Array.from(host.querySelectorAll<HTMLButtonElement>(".video-source-list button"));
    expect(rows[0].querySelector("small")?.textContent).not.toContain("副本");
    expect(rows[1].querySelector("small")?.textContent).toContain("副本 · 劇場版 そらのおとしもの 時計じかけの哀女神");
  } finally {
    root.unmount();
  }
});
