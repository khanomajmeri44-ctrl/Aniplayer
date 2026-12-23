import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import PlayerTimelineControl from "./PlayerTimelineControl";
import { PlayerTimeline } from "../lib/playerTimeline";

describe("live timeline control", () => {
  it("renders the live position and duration without a page-owned time value", () => {
    const timeline = new PlayerTimeline();
    timeline.update(137.75, 1400);
    const html = renderToStaticMarkup(createElement(PlayerTimelineControl, { timeline, active: true, inputProps: { disabled: true } }));
    expect(html).toContain('value="137.75"');
    expect(html).toContain('max="1400"');
    expect(html).toContain("02:17 / 23:20");
    expect(html).toContain('disabled=""');
  });
  it("keeps seek values inside the known duration", () => {
    const timeline = new PlayerTimeline();
    timeline.update(1500, 1400);
    const html = renderToStaticMarkup(createElement(PlayerTimelineControl, { timeline, active: false }));
    expect(html).toContain('value="1400"');
  });
});
