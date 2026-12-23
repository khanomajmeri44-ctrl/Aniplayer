// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PlayerTimelineControl from "./PlayerTimelineControl";
import TimelineSongMarkers, {
  computeClampedTooltipLeftPx,
  findTimelineSegmentAt,
  layoutTimelineSongMarkers,
} from "./TimelineSongMarkers";
import { PlayerTimeline, playbackTimeLabel, timelineTimeFromClientX } from "../lib/playerTimeline";
import type { AcousticTimelineSegment } from "../types";

const SAMPLE_TIMELINE_SEGMENTS: AcousticTimelineSegment[] = [
  {
    kind: "op",
    start: 60,
    end: 150,
    confidence: 0.99,
    source: "chapter",
    song: {
      song_id: 28151022,
      title: "鳥の詩",
      artists: "Lia",
      album: "AIR",
      cover_url: "",
      netease_url: "https://music.163.com/#/song?id=28151022",
    },
  },
  {
    kind: "lyric",
    start: 800,
    end: 870,
    confidence: 0.92,
    source: "onnx_interval",
    song: {
      song_id: 3001,
      title: "Insert Song",
      artists: "Cast",
      album: "Insert",
      cover_url: "",
      netease_url: "https://music.163.com/#/song?id=3001",
    },
  },
  {
    kind: "ed",
    start: 1330,
    end: 1420,
    confidence: 0.98,
    source: "onnx_interval",
    song: {
      song_id: 1001,
      title: "Farewell",
      artists: "Artist",
      album: "ED",
      cover_url: "",
      netease_url: "https://music.163.com/#/song?id=1001",
    },
  },
];

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("TimelineSongMarkers & PlayerTimelineControl integration", () => {
  it("computes clamped percentages and played/unplayed splits", () => {
    const placed = layoutTimelineSongMarkers(SAMPLE_TIMELINE_SEGMENTS, 1420, 105);
    expect(placed).toHaveLength(3);
    expect(placed[0].segment.kind).toBe("op");
    expect(placed[0].leftPct).toBeCloseTo((60 / 1420) * 100, 2);
    expect(placed[0].widthPct).toBeCloseTo((90 / 1420) * 100, 2);
    // Position 105 is exactly halfway through OP (60..150) -> 50% played; lyric/ED are 0% played
    expect(placed[0].playedPct).toBeCloseTo(50, 1);
    expect(placed[1].playedPct).toBe(0);
    expect(placed[2].playedPct).toBe(0);

    expect(findTimelineSegmentAt(SAMPLE_TIMELINE_SEGMENTS, 90)?.kind).toBe("op");
    expect(findTimelineSegmentAt(SAMPLE_TIMELINE_SEGMENTS, 830)?.kind).toBe("lyric");
    expect(findTimelineSegmentAt(SAMPLE_TIMELINE_SEGMENTS, 500)).toBeNull();
  });

  it("renders dimmed unplayed bars, bright played fill, and NO permanent tags above the track", () => {
    const timeline = new PlayerTimeline();
    timeline.update(105, 1420);
    act(() => {
      root.render(
        createElement(PlayerTimelineControl, {
          timeline,
          active: true,
          segments: SAMPLE_TIMELINE_SEGMENTS,
        }),
      );
    });

    const bars = host.querySelectorAll<HTMLElement>(".seek-song-bar");
    expect(bars.length).toBe(3);
    expect(bars[0].dataset.kind).toBe("op");
    expect(bars[0].classList.contains("is-active")).toBe(true);
    expect(bars[0].classList.contains("is-partial")).toBe(true);
    expect(bars[0].querySelector(".seek-song-bar-played")).not.toBeNull();

    // Unplayed future markers stay dimmed with no played fill child
    expect(bars[1].dataset.kind).toBe("lyric");
    expect(bars[1].classList.contains("is-unplayed")).toBe(true);
    expect(bars[1].querySelector(".seek-song-bar-played")).toBeNull();
    expect(bars[2].dataset.kind).toBe("ed");
    expect(bars[2].classList.contains("is-unplayed")).toBe(true);

    // No always-visible floating OP/ED/剧中曲 tags above the progress bar!
    expect(host.querySelector(".seek-song-tag")).toBeNull();
    expect(host.querySelector(".seek-control")?.textContent).toBe("01:45 / 23:40");
  });

  it("shows Liquid Glass hover tooltip with kind badge, song title and timestamp only on hover", () => {
    act(() => {
      root.render(
        createElement(TimelineSongMarkers, {
          segments: SAMPLE_TIMELINE_SEGMENTS,
          duration: 1420,
          position: 0,
          hoverTime: 95,
        }),
      );
    });
    const tip = host.querySelector<HTMLElement>(".seek-hover-tooltip");
    expect(tip).not.toBeNull();
    expect(tip?.textContent).toContain("OP");
    expect(tip?.textContent).toContain("鳥の詩");
    expect(tip?.textContent).toContain("Lia");
    expect(tip?.textContent).toContain("01:35");

    act(() => {
      root.render(
        createElement(TimelineSongMarkers, {
          segments: SAMPLE_TIMELINE_SEGMENTS,
          duration: 1420,
          position: 0,
          hoverTime: 830,
        }),
      );
    });
    const tip2 = host.querySelector<HTMLElement>(".seek-hover-tooltip");
    expect(tip2?.textContent).toContain("剧中曲");
    expect(tip2?.textContent).toContain("Insert Song");
    expect(tip2?.textContent).toContain("13:50");
  });

  it("clamps hover tooltip inside both left and right track bounds", () => {
    // Near left edge (e.g. OP at 7.4% of a 900px track with a 320px wide song title)
    expect(computeClampedTooltipLeftPx(7.4, 900, 320)).toBe(0);
    // Middle of track: stays dead-centered over pointer (450 - 160 = 290)
    expect(computeClampedTooltipLeftPx(50, 900, 320)).toBeCloseTo(290, 3);
    // Near right edge (e.g. ED at 96% of a 900px track): flush against right edge (900 - 320 = 580)
    expect(computeClampedTooltipLeftPx(96, 900, 320)).toBeCloseTo(580, 3);
    // Narrow track where tooltip fills full width: never negative
    expect(computeClampedTooltipLeftPx(10, 260, 260)).toBe(0);

    // Fallback (unmeasured) CSS style stays inside [0, trackWidth - tooltipWidth] at both extremes
    act(() => {
      root.render(
        createElement(TimelineSongMarkers, {
          segments: SAMPLE_TIMELINE_SEGMENTS,
          duration: 1420,
          position: 0,
          hoverTime: 105,
        }),
      );
    });
    const tip = host.querySelector<HTMLElement>(".seek-hover-tooltip");
    expect(tip).not.toBeNull();
    expect(tip?.style.left).toBe("7.39%");
    expect(tip?.style.transform).toBe("translateX(-7.39%)");

    // When DOM layout widths are available, useLayoutEffect clamps pixel left to >= 0 and <= trackWidth - tipWidth
    Object.defineProperty(host, "clientWidth", { configurable: true, value: 900 });
    Object.defineProperty(tip!, "offsetWidth", { configurable: true, value: 320 });
    act(() => {
      root.render(
        createElement(TimelineSongMarkers, {
          segments: SAMPLE_TIMELINE_SEGMENTS,
          duration: 1420,
          position: 0,
          hoverTime: 90,
        }),
      );
    });
    expect(tip?.style.left).toBe("0px");
    expect(tip?.style.transform).toBe("translateX(0)");

    // Hovering ED near right edge clamps to 580px (900 - 320)
    act(() => {
      root.render(
        createElement(TimelineSongMarkers, {
          segments: SAMPLE_TIMELINE_SEGMENTS,
          duration: 1420,
          position: 0,
          hoverTime: 1390,
        }),
      );
    });
    expect(tip?.style.left).toBe("580px");
    expect(tip?.style.transform).toBe("translateX(0)");
  });

  it("aligns hover preview timestamp identically with timelineTimeFromClientX", () => {
    const timeline = new PlayerTimeline();
    timeline.update(0, 1420);
    act(() => {
      root.render(
        createElement(PlayerTimelineControl, {
          timeline,
          active: true,
          segments: SAMPLE_TIMELINE_SEGMENTS,
        }),
      );
    });
    const wrap = host.querySelector<HTMLElement>(".seek-track-wrap")!;
    const rect = { left: 40, right: 940, width: 900, top: 0, bottom: 18, height: 18, x: 40, y: 0, toJSON: () => ({}) };
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(rect);
    const clientX = 40 + 67.5; // 7.5% of 900px -> 106.5s (01:46) inside OP (60..150)
    act(() => {
      wrap.dispatchEvent(new PointerEvent("pointermove", { bubbles: true, clientX, pointerType: "mouse" }));
    });
    const expected = timelineTimeFromClientX(clientX, rect, 1420, 0.1)!;
    expect(expected).toBeCloseTo(106.5, 3);
    const tip = host.querySelector<HTMLElement>(".seek-hover-tooltip");
    expect(tip?.textContent).toContain("OP");
    expect(tip?.textContent).toContain(playbackTimeLabel(expected));
  });
});
