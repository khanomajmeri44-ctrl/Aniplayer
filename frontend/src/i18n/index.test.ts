// @vitest-environment happy-dom
import { StrictMode, act, createElement, useCallback, useSyncExternalStore } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_LOCALE,
  isMessageKey,
  isUiLocale,
  i18nStore,
  localeFromLanguageTag,
  localeNativeName,
  setI18nStorageForTests,
  subscribeLocale,
  tNow,
  useT,
} from "./index";
import { en } from "./messages/en";
import { ja } from "./messages/ja";
import { zhHans } from "./messages/zh-Hans";
import { zhHant } from "./messages/zh-Hant";
import { zhHansAccount } from "./messages/zh-Hans/account";
import { zhHansSettings } from "./messages/zh-Hans/settings";
import { zhHansWatch } from "./messages/zh-Hans/watch";
import { zhHansDetail } from "./messages/zh-Hans/detail";
import { zhHansAgent } from "./messages/zh-Hans/agent";
import { zhHansCatalog } from "./messages/zh-Hans/catalog";
import { zhHansCommon } from "./messages/zh-Hans/common";
import { zhHansUi } from "./messages/zh-Hans/ui";

class MemoryStorage implements Storage {
  private data = new Map<string, string>();
  get length() { return this.data.size; }
  clear() { this.data.clear(); }
  getItem(key: string) { return this.data.has(key) ? this.data.get(key)! : null; }
  key(index: number) { return [...this.data.keys()][index] ?? null; }
  removeItem(key: string) { this.data.delete(key); }
  setItem(key: string, value: string) { this.data.set(key, String(value)); }
}

let storage: MemoryStorage;
let host: HTMLDivElement | undefined;
let root: Root | null = null;

function render(element: React.ReactElement): void {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  act(() => { root!.render(element); });
}

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  storage = new MemoryStorage();
  setI18nStorageForTests(storage);
});

afterEach(() => {
  act(() => { root?.unmount(); });
  root = null;
  host?.remove();
  setI18nStorageForTests(null);
  // 复位语言状态，避免用例间串扰。
  i18nStore.setLocale(DEFAULT_LOCALE, { persist: false });
  i18nStore.setLanguagePersistence("unknown");
  vi.unstubAllGlobals();
});

describe("i18n store", () => {
  it("键位对齐：四语目录键集合与占位符一致（tsc 之外的运行时保险）", () => {
    const sourceKeys = Object.keys(zhHans).sort();
    for (const bundle of [zhHant, ja, en]) {
      expect(Object.keys(bundle).sort()).toEqual(sourceKeys);
    }
    const placeholders = (template: string) => [...template.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort().join(",");
    for (const key of Object.keys(zhHans) as Array<keyof typeof zhHans>) {
      const expected = placeholders(zhHans[key]);
      expect(placeholders(zhHant[key]), `zh-Hant ${key}`).toBe(expected);
      expect(placeholders(ja[key]), `ja ${key}`).toBe(expected);
      expect(placeholders(en[key]), `en ${key}`).toBe(expected);
    }
  });

  it("域文件键唯一：合并总键数等于各域键数之和（跨域重复键会被 spread 静默覆盖）", () => {
    const domains = [zhHansCommon, zhHansCatalog, zhHansUi, zhHansAccount, zhHansSettings, zhHansWatch, zhHansDetail, zhHansAgent];
    const domainKeys = domains.flatMap((domain) => Object.keys(domain));
    const uniqueKeys = new Set(domainKeys);
    expect([...uniqueKeys].sort()).toEqual(domainKeys.sort());
    expect(Object.keys(zhHans).length).toBe(uniqueKeys.size);
  });

  it("域键前缀纪律：每个键只属于其域文件的约定前缀（防跨域撞名）", () => {
    const prefixOf = (domain: Record<string, string>, prefixes: string[]) => {
      for (const key of Object.keys(domain)) {
        expect(prefixes.some((prefix) => key.startsWith(prefix)), `key ${key}`).toBe(true);
      }
    };
    prefixOf(zhHansAccount, ["acct."]);
    prefixOf(zhHansSettings, ["set."]);
    prefixOf(zhHansWatch, ["watch."]);
    prefixOf(zhHansDetail, ["detail."]);
    prefixOf(zhHansAgent, ["agent."]);
  });

  it("切换语言后 tNow 翻译并更新 html lang", () => {
    expect(tNow("settings.language.title")).toBe("界面语言");
    i18nStore.setLocale("ja");
    expect(tNow("settings.language.title")).toBe("表示言語");
    expect(document.documentElement.lang).toBe("ja");
    i18nStore.setLocale("zh-Hant");
    expect(document.documentElement.lang).toBe("zh-TW");
  });

  it("插值参数渲染，缺失参数保留占位符", () => {
    i18nStore.setLocale("en");
    expect(tNow("jobs.subscribe.title", { title: "Frieren" })).toBe("Follow: Frieren");
    expect(tNow("jobs.subscribe.title")).toBe("Follow: {title}");
  });

  it("显式选择写设备快照；浏览器检测不落快照", () => {
    i18nStore.setLocale("en", { persist: true });
    expect(storage.getItem("ab-lang-last")).toBe("en");
    i18nStore.setLocale("ja", { persist: false });
    expect(storage.getItem("ab-lang-last")).toBe("en");
  });

  it("loadLastSnapshot 恢复有效快照，损坏快照按无快照处理", () => {
    storage.setItem("ab-lang-last", "ja");
    expect(i18nStore.loadLastSnapshot()).toBe(true);
    expect(i18nStore.locale).toBe("ja");
    storage.setItem("ab-lang-last", "klingon");
    i18nStore.setLocale(DEFAULT_LOCALE, { persist: false });
    expect(i18nStore.loadLastSnapshot()).toBe(false);
    expect(i18nStore.locale).toBe(DEFAULT_LOCALE);
  });

  it("浏览器语言映射：地区变体归并，无匹配回退 null", () => {
    expect(localeFromLanguageTag("zh-CN")).toBe("zh-Hans");
    expect(localeFromLanguageTag("zh-SG")).toBe("zh-Hans");
    expect(localeFromLanguageTag("zh")).toBe("zh-Hans");
    expect(localeFromLanguageTag("zh-TW")).toBe("zh-Hant");
    expect(localeFromLanguageTag("zh-Hant-HK")).toBe("zh-Hant");
    expect(localeFromLanguageTag("ja-JP")).toBe("ja");
    expect(localeFromLanguageTag("en-US")).toBe("en");
    expect(localeFromLanguageTag("fr-FR")).toBeNull();
  });

  it("isMessageKey 窄化后端键；isUiLocale 校验偏好值", () => {
    expect(isMessageKey("jobs.canceled")).toBe(true);
    expect(isMessageKey("jobs.not.a.key")).toBe(false);
    expect(isUiLocale("ja")).toBe(true);
    expect(isUiLocale("zh")).toBe(false);
  });

  it("语言持久化状态变更通知订阅者（device-only 提示驱动）", () => {
    let notified = 0;
    const unsubscribe = subscribeLocale(() => { notified += 1; });
    i18nStore.setLanguagePersistence("device-only");
    expect(i18nStore.languagePersistence).toBe("device-only");
    expect(notified).toBe(1);
    i18nStore.setLanguagePersistence("device-only"); // 幂等不重复通知
    expect(notified).toBe(1);
    unsubscribe();
  });

  it("显式选择当前已激活的默认语言仍写入设备快照并同步 html lang", () => {
    document.documentElement.lang = "";
    i18nStore.setLocale(DEFAULT_LOCALE, { persist: false });
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(storage.getItem("ab-lang-last")).toBeNull();

    document.documentElement.lang = "";
    i18nStore.setLocale(DEFAULT_LOCALE, { persist: true });
    expect(storage.getItem("ab-lang-last")).toBe(DEFAULT_LOCALE);
    expect(document.documentElement.lang).toBe("zh-CN");
  });

  it("localeNativeName 返回原生名", () => {
    expect(localeNativeName("zh-Hans")).toBe("简体中文");
    expect(localeNativeName("en")).toBe("English");
  });
});

function LocaleProbe() {
  const t = useT();
  const locale = useSyncExternalStore(subscribeLocale, () => i18nStore.locale);
  const report = useCallback(() => `${locale}:${t("settings.language.title")}`, [locale, t]);
  return createElement("button", { onClick: () => { void report(); }, "data-locale": locale, "data-label": report() });
}

describe("useT 订阅重渲染", () => {
  it("语言切换只触发订阅组件重渲染，不重挂载", () => {
    render(createElement(StrictMode, null, createElement(LocaleProbe)));
    const button = host!.querySelector("button")!;
    expect(button.dataset.locale).toBe("zh-Hans");
    const node = button; // 同一 DOM 节点 = 未重挂
    act(() => { i18nStore.setLocale("en"); });
    expect(node.dataset.locale).toBe("en");
    expect(node.dataset.label).toBe("en:Language");
  });
});
