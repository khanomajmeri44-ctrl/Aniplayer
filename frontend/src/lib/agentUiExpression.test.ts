import { describe, expect, it } from "vitest";
import {
  buildAgentUiScope,
  evaluateExpression,
  evaluateTemplate,
  readStatePath,
  writeStatePath,
} from "./agentUiExpression";

describe("agentUiExpression", () => {
  it("handles operator precedence, ternary, logical, nullish and comparisons", () => {
    const scope = buildAgentUiScope({ score: 8.5, count: 3, empty: null });
    expect(evaluateExpression("1 + 2 * 3", scope)).toBe(7);
    expect(evaluateExpression("(1 + 2) * 3", scope)).toBe(9);
    expect(evaluateExpression("-5 + 10", scope)).toBe(5);
    expect(evaluateExpression("state.score >= 8 ? '高分' : '一般'", scope)).toBe("高分");
    expect(evaluateExpression("state.score < 8 ? '低' : state.count > 2 ? '多' : '少'", scope)).toBe("多");
    expect(evaluateExpression("state.empty ?? '默认'", scope)).toBe("默认");
    expect(evaluateExpression("state.count > 0 && state.score >= 8", scope)).toBe(true);
    expect(evaluateExpression("!false || false", scope)).toBe(true);
  });

  it("supports whitelisted pure functions", () => {
    const scope = buildAgentUiScope({
      items: [
        { title: "A", rating: 8.2, tag: "校园" },
        { title: "B", rating: 9.4, tag: "奇幻" },
        { title: "C", rating: 7.4, tag: "校园" },
      ],
    });
    expect(evaluateExpression("count(state.items)", scope)).toBe(3);
    expect(evaluateExpression("round(avg(state.items, 'rating'), 2)", scope)).toBe(8.33);
    expect(evaluateExpression("sum(state.items, 'rating')", scope)).toBe(25);
    expect(evaluateExpression("count(filter(state.items, 'tag', '校园'))", scope)).toBe(2);
    expect(evaluateExpression("percent(3, 12)", scope)).toBe("25%");
    expect(evaluateExpression("clamp(150, 0, 100)", scope)).toBe(100);
    expect(evaluateExpression("fixed(8.234, 1)", scope)).toBe("8.2");
    expect(evaluateExpression("includes('AniPlayer', 'player')", scope)).toBe(true);
    expect(evaluateExpression("join(['a', 'b', 'c'], ' / ')", scope)).toBe("a / b / c");
  });

  it("blocks prototype chain, dangerous tokens, disallowed calls and getters", () => {
    let getterTriggered = false;
    const sneaky: Record<string, unknown> = { ok: 1 };
    Object.defineProperty(sneaky, "trap", {
      enumerable: true,
      get() {
        getterTriggered = true;
        return "pwned";
      },
    });
    const scope = buildAgentUiScope({ sneaky: null }, { sneaky });

    for (const bad of [
      "__proto__",
      "state.__proto__",
      "state.constructor",
      "constructor.constructor('return 1')()",
      "prototype",
      "eval('1+1')",
      "window.location",
      "document.cookie",
      "globalThis",
      "alert(1)",
      "state['__proto__']",
    ]) {
      expect(evaluateExpression(bad, scope)).toBeUndefined();
    }

    expect(evaluateExpression("sneaky.ok", scope)).toBe(1);
    expect(evaluateExpression("sneaky.trap", scope)).toBeUndefined();
    expect(getterTriggered).toBe(false);
  });

  it("evaluates full expressions as native types and interpolates mixed strings safely", () => {
    const scope = buildAgentUiScope({ minScore: 8, items: [{ title: "轻音少女", rating: 8.2 }] });
    expect(evaluateTemplate("{{ state.minScore }}", scope)).toBe(8);
    expect(evaluateTemplate("{{ state.items }}", scope)).toEqual([{ title: "轻音少女", rating: 8.2 }]);
    expect(evaluateTemplate("最低分：{{ state.minScore }} 分，共 {{ len(state.items) }} 部", scope)).toBe("最低分：8 分，共 1 部");
    expect(evaluateTemplate("缺失：{{ state.missing }}!", scope)).toBe("缺失：!");
    expect(evaluateTemplate({ a: "{{ state.minScore }}", b: ["{{ state.items[0].title }}"] }, scope)).toEqual({
      a: 8,
      b: ["轻音少女"],
    });
  });

  it("reads and writes nested state paths with or without state. prefix while rejecting prototype paths", () => {
    const base = { filter: { query: "校园" }, minScore: 7 };
    expect(readStatePath(base, "state.filter.query")).toBe("校园");
    expect(readStatePath(base, "filter.query")).toBe("校园");

    const updated = writeStatePath(base, "state.filter.query", "治愈");
    expect(readStatePath(updated, "filter.query")).toBe("治愈");
    expect(readStatePath(base, "filter.query")).toBe("校园");

    const ignored = writeStatePath(base, "__proto__.polluted", true);
    expect(ignored).toBe(base);
    expect(({} as Record<string, unknown>).polluted).toBeUndefined();
  });
});
