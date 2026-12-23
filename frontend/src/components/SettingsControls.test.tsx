// @vitest-environment happy-dom
import { act, createElement, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SettingsSegmented, SettingsSelect, SettingsToggle } from "./SettingsControls";

let root: Root;
let host: HTMLDivElement;
const changes: string[] = [];

const interact = (action: () => void) => act(async () => { action(); await Promise.resolve(); });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
const trigger = () => host.querySelector<HTMLButtonElement>(".settings-select-trigger")!;
const options = () => [...document.body.querySelectorAll<HTMLButtonElement>('button[role="option"]')];
const typeInto = async (target: HTMLInputElement, value: string) => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(target, value);
  target.dispatchEvent(new Event("input", { bubbles: true }));
  await Promise.resolve();
};

function SelectHarness() {
  const [value, setValue] = useState("b");
  return createElement(SettingsSelect, {
    label: "测试下拉",
    value,
    searchable: true,
    options: [
      { value: "a", label: "Alpha", hint: "A 选项" },
      { value: "b", label: "Beta" },
      { value: "c", label: "Gamma" },
      { value: "d", label: "Delta", disabled: true },
    ],
    onChange: (next: string) => { setValue(next); changes.push(next); },
  });
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  changes.length = 0;
});
afterEach(async () => {
  await interact(() => root.unmount());
  host.remove();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("SettingsSelect", () => {
  it("opens a portal listbox, selects an option and closes", async () => {
    await interact(() => root.render(createElement(SelectHarness)));
    expect(trigger().textContent).toContain("Beta");
    await interact(() => trigger().click());
    await settle();
    expect(options()).toHaveLength(4);
    const alpha = options().find((option) => option.textContent?.includes("Alpha"))!;
    await interact(() => alpha.click());
    expect(changes).toEqual(["a"]);
    expect(trigger().textContent).toContain("Alpha");
    expect(options()).toHaveLength(0);
  });

  it("filters options through the search field", async () => {
    await interact(() => root.render(createElement(SelectHarness)));
    await interact(() => trigger().click());
    await settle();
    const search = document.body.querySelector<HTMLInputElement>('input[aria-label="搜索选项"]')!;
    await interact(() => { void typeInto(search, "gam"); });
    expect(options()).toHaveLength(1);
    expect(options()[0].textContent).toContain("Gamma");
    await interact(() => options()[0].click());
    expect(changes).toEqual(["c"]);
  });

  it("supports arrow keys, enter and escape", async () => {
    await interact(() => root.render(createElement(SelectHarness)));
    await interact(() => trigger().dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })));
    await settle();
    const popover = document.body.querySelector<HTMLDivElement>(".settings-select-popover")!;
    await interact(() => popover.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })));
    await interact(() => popover.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
    expect(changes).toEqual(["c"]);
    await interact(() => trigger().click());
    await settle();
    await interact(() => document.body.querySelector<HTMLDivElement>(".settings-select-popover")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(options()).toHaveLength(0);
  });

  it("does not open when disabled", async () => {
    await interact(() => root.render(createElement(SettingsSelect, { label: "禁用", value: "", options: [{ value: "a", label: "A" }], disabled: true, onChange: () => undefined })));
    expect(trigger().disabled).toBe(true);
    await interact(() => trigger().click());
    expect(options()).toHaveLength(0);
  });
});

describe("SettingsSegmented and SettingsToggle", () => {
  it("reports segmented changes and keeps selection state", async () => {
    const seen: string[] = [];
    await interact(() => root.render(createElement(SettingsSegmented, {
      label: "来源顺序", value: "bangumi", options: [{ value: "bangumi", label: "Bangumi" }, { value: "tmdb", label: "TMDB" }],
      onChange: (next: string) => seen.push(next),
    })));
    const tmdb = [...host.querySelectorAll<HTMLButtonElement>("button")].find((button) => button.textContent === "TMDB")!;
    expect(tmdb.getAttribute("aria-checked")).toBe("false");
    await interact(() => tmdb.click());
    expect(seen).toEqual(["tmdb"]);
  });

  it("uses a switch row with an accessible checkbox", async () => {
    const seen: boolean[] = [];
    await interact(() => root.render(createElement(SettingsToggle, { label: "启用测试", checked: false, onChange: (next: boolean) => seen.push(next) })));
    const input = host.querySelector<HTMLInputElement>('input[type="checkbox"][aria-label="启用测试"]')!;
    expect(input.checked).toBe(false);
    await interact(() => input.click());
    expect(seen).toEqual([true]);
  });
});

describe("contextual help", () => {
  it("shows toggle help on demand, supports focus and Escape, and never changes the value", async () => {
    const changed: boolean[] = [];
    await interact(() => root.render(<SettingsToggle label="Feature" hint="When to enable" checked={false} onChange={value => changed.push(value)} />));
    expect(document.body.textContent).not.toContain("When to enable");
    const help = host.querySelector<HTMLElement>(".settings-hint");
    expect(help).toBeTruthy();
    await interact(() => help!.focus());
    const tooltip = document.querySelector('[role="tooltip"]');
    expect(tooltip?.textContent).toBe("When to enable");
    expect(help!.getAttribute("aria-describedby")).toBe(tooltip?.id);
    await interact(() => help!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(document.querySelector('[role="tooltip"]')).toBeNull();
    await interact(() => help!.click());
    expect(document.querySelector('[role="tooltip"]')?.textContent).toBe("When to enable");
    expect(changed).toEqual([]);
    await interact(() => host.querySelector("label")!.click());
    expect(changed).toEqual([true]);
  });

  it("keeps explanations off the page until hovered and cleans up when the field disappears", async () => {
    await interact(() => root.render(<SettingsSegmented label="Protocol" hint="Choose a transport" value="a" options={[{ value: "a", label: "A" }]} onChange={() => undefined} />));
    expect(document.body.textContent).not.toContain("Choose a transport");
    const trigger = host.querySelector<HTMLElement>(".settings-hint")!;
    await interact(() => trigger.dispatchEvent(new MouseEvent("mouseover", { bubbles: true })));
    expect(document.querySelector('[role="tooltip"]')?.textContent).toBe("Choose a transport");
    await interact(() => root.render(null));
    expect(document.querySelector('[role="tooltip"]')).toBeNull();
  });
});
