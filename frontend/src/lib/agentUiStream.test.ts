import { describe, expect, it } from "vitest";
import { MAX_AGENT_UI_STREAM_CHARS } from "../agentUi";
import { parseStreamingAgentUi, repairJsonPrefix } from "./agentUiStream";

describe("agentUiStream", () => {
  const fullPayload = JSON.stringify({
    document: {
      version: 1,
      title: "候选清单",
      state: { minScore: 8, active: true, note: null },
      root: {
        type: "stack",
        props: { gap: 12 },
        children: [
          { type: "text", props: { text: "第一项 \"引号\" 测试" } },
          { type: "badge", props: { label: "已完结", tone: "success" } },
        ],
      },
    },
  });

  it("parses complete render_ui JSON arguments", () => {
    const doc = parseStreamingAgentUi({ tool: "render_ui", arguments: fullPayload });
    expect(doc?.title).toBe("候选清单");
    expect(doc?.root.children).toHaveLength(2);
  });

  it("recovers or safely returns undefined across every truncation boundary", () => {
    let recovered = 0;
    for (let i = 0; i <= fullPayload.length; i += 3) {
      const slice = fullPayload.slice(0, i);
      const doc = parseStreamingAgentUi({ tool: "render_ui", arguments: slice });
      if (doc) {
        recovered += 1;
        expect(doc.version).toBe(1);
        expect(doc.root.type).toBe("stack");
      }
    }
    expect(recovered).toBeGreaterThan(10);
  });

  it("handles tricky JSON tails (escape, unicode escape, partial keyword/number, colon, comma, dangling key)", () => {
    const cases = [
      '{"document":{"version":1,"root":{"type":"text","props":{"text":"hello\\',
      '{"document":{"version":1,"root":{"type":"text","props":{"text":"hello\\u4e',
      '{"document":{"version":1,"root":{"type":"stack","children":[{"type":"text","props":{"text":"a"}},',
      '{"document":{"version":1,"root":{"type":"text","props":{"text":',
      '{"document":{"version":1,"root":{"type":"text","props":{"te',
      '{"document":{"version":1,"state":{"flag":tru},"root":{"type":"text","props":{"text":"ok"}}}}',
      '{"document":{"version":1,"root":{"type":"text","props":{"text":"ok","opacity":0.',
      '{"document":{"version":1,"root":{"type":"text","props":{"text":"ok","opacity":-',
    ];
    for (const raw of cases) {
      expect(() => repairJsonPrefix(raw)).not.toThrow();
    }
    expect(parseStreamingAgentUi({ tool: "render_ui", arguments: cases[0] })?.root.props.text).toBe("hello");
    expect(parseStreamingAgentUi({ tool: "render_ui", arguments: cases[1] })?.root.props.text).toBe("hello");
    expect(parseStreamingAgentUi({ tool: "render_ui", arguments: cases[2] })?.root.children).toHaveLength(1);
    expect(parseStreamingAgentUi({ tool: "render_ui", arguments: cases[3] })?.root.type).toBe("text");
    expect(parseStreamingAgentUi({ tool: "render_ui", arguments: cases[4] })?.root.type).toBe("text");
    expect(parseStreamingAgentUi({ tool: "render_ui", arguments: cases[6] })?.root.props.text).toBe("ok");
  });

  it("strips unsafe HTML and non-local images even in streaming drafts and matches 130k cap", () => {
    expect(MAX_AGENT_UI_STREAM_CHARS).toBe(130_000);
    const unsafe = JSON.stringify({
      document: {
        version: 1,
        root: {
          type: "stack",
          children: [
            { type: "html", id: "app", props: { html: "<script>alert(1)</script>" } },
            { type: "image", props: { src: "https://evil.example/x.png" } },
          ],
        },
      },
    });
    const doc = parseStreamingAgentUi({ tool: "render_ui", arguments: unsafe });
    expect(doc?.root.children?.[0].props.html).toBe("");
    expect(doc?.root.children?.[1].props.src).toBeUndefined();
    expect(parseStreamingAgentUi({ tool: "render_ui", arguments: "not json" })).toBeUndefined();
    expect(parseStreamingAgentUi(null)).toBeUndefined();
  });
});
