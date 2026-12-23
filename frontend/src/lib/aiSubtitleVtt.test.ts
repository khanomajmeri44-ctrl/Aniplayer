import { describe, expect, it } from "vitest";
import { activeAiSubtitleCues, parseAiSubtitleVtt } from "./aiSubtitleVtt";

describe("aiSubtitleVtt", () => {
  it("parses bilingual dialogue, multi-speaker alt, and OP/ED/lyric cues with semantic roles", () => {
    const vtt = [
      "WEBVTT",
      "",
      "00:00:01.000 --> 00:00:04.000 line:90% position:50% x-track:dialogue",
      "这正是我们寻找的星空",
      "これこそ私たちが探していた星空だ",
      "",
      "00:00:05.000 --> 00:00:08.500 line:6% position:50% x-track:op x-role:song",
      "<c.ani-op.ani-op-zh>穿越星海奔向黎明</c>",
      "<i><c.ani-op.ani-op-src>星海を越えて夜明けへ</c></i>",
      "",
      "00:00:10.000 --> 00:00:13.000 line:80% position:50% x-track:dialogue x-speaker:alt",
      "笨蛋，快看前面！",
      "バカ、前を見て！",
      "",
    ].join("\n");

    const cues = parseAiSubtitleVtt(vtt);
    expect(cues).toHaveLength(3);
    expect(cues[0]).toMatchObject({
      start: 1,
      end: 4,
      track: "dialogue",
      speaker: "primary",
      zh: "这正是我们寻找的星空",
      src: "これこそ私たちが探していた星空だ",
    });
    expect(cues[1]).toMatchObject({
      start: 5,
      end: 8.5,
      track: "op",
      speaker: "primary",
      zh: "穿越星海奔向黎明",
      src: "星海を越えて夜明けへ",
    });
    expect(cues[2]).toMatchObject({
      start: 10,
      end: 13,
      track: "dialogue",
      speaker: "alt",
      zh: "笨蛋，快看前面！",
      src: "バカ、前を見て！",
    });

    expect(activeAiSubtitleCues(cues, 2.5).map((c) => c.zh)).toEqual(["这正是我们寻找的星空"]);
    expect(activeAiSubtitleCues(cues, 6.0).map((c) => c.track)).toEqual(["op"]);
    expect(activeAiSubtitleCues(cues, 9.0)).toEqual([]);
  });
});
