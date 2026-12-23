// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { i18nStore, useT } from "../i18n";
import { en } from "../i18n/messages/en";
import { ja } from "../i18n/messages/ja";
import { AppMessages } from "./AppMessages";

let host: HTMLDivElement;
let root: Root;

async function settle(work: () => void) {
  await act(async () => {
    work();
    await Promise.resolve();
  });
}

function Player() {
  const t = useT();
  return <><video /><span>{t("set.ui.close")}</span></>;
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await settle(() => root.unmount());
  host.remove();
  i18nStore.setLocale("zh-Hans", { persist: false });
  vi.unstubAllGlobals();
  vi.doUnmock("../i18n/messages/en");
  vi.doUnmock("../i18n/messages/ja");
  vi.doUnmock("../i18n/messages/zh-Hant");
});

it("keeps the mounted player during delayed catalog switches and ignores a late selection", async () => {
  let resolveEnglish!: () => void;
  const english = new Promise<void>(resolve => { resolveEnglish = resolve; });
  vi.doMock("../i18n/messages/en", async () => { await english; return { en }; });
  vi.doMock("../i18n/messages/ja", () => ({ ja }));
  await settle(() => root.render(<AppMessages><Player /></AppMessages>));
  const original = host.querySelector("video");
  expect(original).not.toBeNull();
  await settle(() => { i18nStore.setLocale("en", { persist: false }); });
  expect(host.querySelector("[role=status]")).toBeNull();
  expect(host.querySelector("video")).toBe(original);
  expect(host.querySelector("span")?.textContent).toBe("关闭");
  await settle(() => { i18nStore.setLocale("ja", { persist: false }); });
  await vi.waitFor(() => expect(host.querySelector("span")?.textContent).toBe(ja["set.ui.close"]));
  expect(host.querySelector("video")).toBe(original);
  await act(async () => { resolveEnglish(); await english; });
  expect(i18nStore.locale).toBe("ja");
  expect(host.querySelector("span")?.textContent).toBe(ja["set.ui.close"]);
  await settle(() => { i18nStore.setLocale("en", { persist: false }); });
  await vi.waitFor(() => expect(host.querySelector("span")?.textContent).toBe(en["set.ui.close"]));
  expect(host.querySelector("video")).toBe(original);
});

it("presents a localized recovery action on failure and does not retry in a loop", async () => {
  const failed = vi.fn(() => { throw new Error("offline"); });
  vi.doMock("../i18n/messages/zh-Hant", failed);
  i18nStore.setLocale("zh-Hant", { persist: false });
  await settle(() => root.render(<AppMessages><Player /></AppMessages>));
  await vi.waitFor(() => expect(host.querySelector("[role=alert] button")?.textContent).toBe("重試"));
  expect(host.querySelector("video")).toBeNull();
  await settle(() => root.render(<AppMessages><Player /></AppMessages>));
  expect(failed).toHaveBeenCalledTimes(1);
  await settle(() => { i18nStore.setLocale("zh-Hans", { persist: false }); });
  const video = host.querySelector("video");
  expect(video).not.toBeNull();
  await settle(() => { i18nStore.setLocale("zh-Hant", { persist: false }); });
  await vi.waitFor(() => expect(host.querySelector("[role=alert]")).not.toBeNull());
  expect(host.querySelector("video")).toBe(video);
  expect(host.querySelector("span")?.textContent).toBe("关闭");
  expect(failed).toHaveBeenCalledTimes(1);
});
