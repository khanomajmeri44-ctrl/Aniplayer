/**
 * 前端 i18n 核心（B1 全栈四语）。
 *
 * 设计（与 lib/theme.ts 的设备级快照模式镜像）：
 * - 模块级 store + useSyncExternalStore：组件经 useT()/useLocale() 订阅重渲染，
 *   既有手写 createRoot 测试无需 Provider（默认 zh-Hans，键缺失回退源目录）。
 * - 设备级快照 `ab-lang-last`：main.tsx 渲染前同步恢复，登录页/启动屏不闪默认语言；
 *   认证解析后由 App 按账号偏好（ui_language）精确校正（镜像 themeStore.load）。
 * - 浏览器语言检测仅在「无快照的首次访问」执行，且不写快照：用户显式选择或
 *   账号偏好校正后才落快照，浏览器跟随模式保持跟随。
 * - tNow() 供非响应式上下文（lib 回调、api 错误构造）读取当前语言。
 */
import { createContext, useCallback, useContext, useSyncExternalStore } from "react";
import { messagesFor } from "./catalogs";
import type { MessageKey } from "./messages/zh-Hans";
import { zhHans } from "./messages/zh-Hans";

export type UiLocale = "zh-Hans" | "zh-Hant" | "ja" | "en";
export type { MessageKey } from "./messages/zh-Hans";
export type MessageParams = Record<string, string | number>;
export type TranslateFn = (key: MessageKey, params?: MessageParams) => string;

export const UI_LOCALES: readonly UiLocale[] = ["zh-Hans", "zh-Hant", "ja", "en"];
export const DEFAULT_LOCALE: UiLocale = "zh-Hans";

/** html lang 属性值（zh 简体映射 zh-CN、繁体映射 zh-TW）。 */
const HTML_LANG: Record<UiLocale, string> = {
  "zh-Hans": "zh-CN",
  "zh-Hant": "zh-TW",
  ja: "ja",
  en: "en",
};

/** 语言选项的原生名（各语言下均以自身名字显示，不翻译）。 */
const NATIVE_NAMES: Record<UiLocale, string> = {
  "zh-Hans": "简体中文",
  "zh-Hant": "繁體中文",
  ja: "日本語",
  en: "English",
};

/** 登录页等紧凑场景用的短标签。 */
const SHORT_NAMES: Record<UiLocale, string> = {
  "zh-Hans": "简体",
  "zh-Hant": "繁體",
  ja: "日本語",
  en: "EN",
};

export function isUiLocale(value: unknown): value is UiLocale {
  return typeof value === "string" && (UI_LOCALES as readonly string[]).includes(value);
}

/** 后端提供的消息键（jobs.* 等）进入渲染前的窄化校验。 */
export function isMessageKey(value: unknown): value is MessageKey {
  return typeof value === "string" && Object.prototype.hasOwnProperty.call(zhHans, value);
}

export function localeNativeName(locale: UiLocale): string {
  return NATIVE_NAMES[locale];
}

export function localeShortName(locale: UiLocale): string {
  return SHORT_NAMES[locale];
}

function interpolate(template: string, params?: MessageParams): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) => (
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : match
  ));
}

function translate(locale: UiLocale, key: MessageKey, params?: MessageParams): string {
  const bundle = messagesFor(locale);
  const template = bundle[key] ?? zhHans[key] ?? key;
  return interpolate(template, params);
}

// ---------------------------------------------------------------------------
// 设备级快照存储（镜像 theme.ts 的 storage 守卫与测试注入）。

const LAST_LANG_KEY = "ab-lang-last";

let storageOverride: Storage | null | undefined;

/** 测试注入：node 环境无 localStorage。 */
export function setI18nStorageForTests(storage: Storage | null): void {
  storageOverride = storage;
}

function i18nStorage(): Storage | null {
  if (storageOverride !== undefined) return storageOverride;
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

function persistLastSnapshot(locale: UiLocale): void {
  const store = i18nStorage();
  if (!store) return;
  try {
    store.setItem(LAST_LANG_KEY, locale);
  } catch {
    // 存储不可用（隐私模式）：语言仅本会话生效。
  }
}

// ---------------------------------------------------------------------------
// 语言偏好「账号持久化」状态：设备级切换恒生效；旧服务端忽略 ui_language 键
// 仍返回 ok:true 时标记 device-only，界面如实提示（不误报账号已保存）。

export type LanguagePersistence = "unknown" | "saved" | "device-only";

export interface I18nStateSnapshot {
  locale: UiLocale;
  languagePersistence: LanguagePersistence;
}

function stateEquals(a: I18nStateSnapshot, b: I18nStateSnapshot): boolean {
  return a.locale === b.locale && a.languagePersistence === b.languagePersistence;
}

let i18nState: I18nStateSnapshot = { locale: DEFAULT_LOCALE, languagePersistence: "unknown" };
const listeners = new Set<() => void>();

/** useSyncExternalStore 订阅口（稳定引用）。 */
export function subscribeLocale(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function emit(): void {
  listeners.forEach((listener) => listener());
}

function applyLocaleDocument(locale: UiLocale): void {
  if (typeof document === "undefined") return;
  document.documentElement.lang = HTML_LANG[locale];
}

export const i18nStore = {
  get snapshot(): I18nStateSnapshot {
    return i18nState;
  },
  get locale(): UiLocale {
    return i18nState.locale;
  },
  get languagePersistence(): LanguagePersistence {
    return i18nState.languagePersistence;
  },

  /** 应用语言。persist=true 时写设备快照（显式选择与账号校正用；
   * 浏览器检测跟随不落快照，保持后续访问继续跟随浏览器）。 */
  setLocale(locale: UiLocale, options?: { persist?: boolean }): void {
    const persist = options?.persist !== false;
    const next: I18nStateSnapshot = { locale, languagePersistence: i18nState.languagePersistence };
    if (persist) persistLastSnapshot(locale);
    if (stateEquals(next, i18nState)) {
      applyLocaleDocument(locale);
      return;
    }
    i18nState = next;
    applyLocaleDocument(locale);
    emit();
  },

  /** 账号持久化状态回写（保存成功= saved；旧后端忽略键= device-only）。 */
  setLanguagePersistence(value: LanguagePersistence): void {
    const next: I18nStateSnapshot = { locale: i18nState.locale, languagePersistence: value };
    if (stateEquals(next, i18nState)) return;
    i18nState = next;
    emit();
  },

  /** 首帧前同步恢复上次会话的语言（main.tsx 渲染前调用）。返回是否有有效快照。 */
  loadLastSnapshot(): boolean {
    const store = i18nStorage();
    if (!store) return false;
    try {
      const raw = store.getItem(LAST_LANG_KEY);
      if (!raw || !isUiLocale(raw)) return false;
      i18nStore.setLocale(raw, { persist: false });
      return true;
    } catch {
      return false; // 快照损坏按无快照处理，回落默认/浏览器语言。
    }
  },

  /** 浏览器语言映射（zh 地区变体归并；无匹配返回 null）。 */
  browserLocale(): UiLocale | null {
    if (typeof navigator === "undefined") return null;
    const candidates = (navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language]) as ReadonlyArray<string | undefined>;
    for (const tag of candidates) {
      const mapped = localeFromLanguageTag(tag);
      if (mapped) return mapped;
    }
    return null;
  },
};

/** 单个 BCP47/HTTP 语言标记 → 支持语言（与后端 resolve_locale 同规则）。 */
export function localeFromLanguageTag(tag: string | undefined | null): UiLocale | null {
  if (!tag) return null;
  const lower = tag.toLowerCase().trim();
  if (!lower) return null;
  if (lower.startsWith("zh")) {
    if (/(tw|hk|mo|hant)/.test(lower)) return "zh-Hant";
    return "zh-Hans"; // zh-CN/zh-SG/zh-Hans*/裸 zh
  }
  if (lower.startsWith("ja")) return "ja";
  if (lower.startsWith("en")) return "en";
  return null;
}

// ---------------------------------------------------------------------------
// 渲染 API。

/** 非响应式翻译：事件回调 / lib 模块在调用时读取当前语言。
 * 组件渲染路径必须用 useT()（locale 变化才会重渲染）。 */
export function tNow(key: MessageKey, params?: MessageParams): string {
  return translate(i18nState.locale, key, params);
}

/** 订阅式 locale（组件用；引用稳定，触发重渲染）。
 * getServerSnapshot 与客户端同源：本应用为纯 CSR + 测试期 renderToStaticMarkup，
 * 不做 SSR 水合，但 React 19 在静态渲染路径强制要求该参数（缺失即抛错，
 * agentChat.test.ts 等静态渲染用例因此必须能取快照）。 */
export const RenderedLocale = createContext<UiLocale | null>(null);

export function useLocale(): UiLocale {
  const shown = useContext(RenderedLocale);
  const selected = useSyncExternalStore(subscribeLocale, () => i18nStore.locale, () => i18nStore.locale);
  return shown ?? selected;
}

/** 订阅式翻译函数：locale 变化时 t 换新引用，useMemo 依赖自然失效。 */
export function useT(): TranslateFn {
  const locale = useLocale();
  return useCallback((key: MessageKey, params?: MessageParams) => translate(locale, key, params), [locale]);
}
