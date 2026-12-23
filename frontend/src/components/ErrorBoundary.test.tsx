// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ErrorBoundary } from "./ErrorBoundary";

// FE-01 回归: 渲染期抛错必须落到边界 fallback(可重试/可回片库), 而不是
// 卸载整棵树白屏; 瞬时错误经"重试"恢复。

function Boom(): never {
  throw new Error("boom");
}

let root: Root;
let host: HTMLDivElement;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(() => {
  void act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ErrorBoundary", () => {
  it("renders children untouched when no error", () => {
    void act(() => {
      root.render(createElement(ErrorBoundary, null, createElement("div", null, "ok-content")));
    });
    expect(host.textContent).toContain("ok-content");
    expect(host.textContent).not.toContain("页面出现问题");
  });

  it("renders fallback instead of blanking the tree on render error", () => {
    void act(() => {
      root.render(createElement(ErrorBoundary, null, createElement(Boom)));
    });
    expect(host.textContent).toContain("页面出现问题");
    expect(host.textContent).toContain("boom");
    expect(host.querySelector("[role=alert]")).not.toBeNull();
    expect(host.querySelector("a[href='/library']")).not.toBeNull();
  });

  it("recovers via retry after a transient error", () => {
    let shouldThrow = true;
    const Flaky = (): string => {
      if (shouldThrow) throw new Error("transient");
      return "recovered-content";
    };
    void act(() => {
      root.render(createElement(ErrorBoundary, null, createElement(Flaky)));
    });
    expect(host.textContent).toContain("页面出现问题");
    shouldThrow = false;
    const retry = Array.from(host.querySelectorAll("button")).find((button) => button.textContent === "重试");
    if (!retry) throw new Error("retry button missing");
    void act(() => {
      retry.click();
    });
    expect(host.textContent).toContain("recovered-content");
  });
});
