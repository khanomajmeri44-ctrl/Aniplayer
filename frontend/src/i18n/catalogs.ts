import type { UiLocale } from "./index";
import { enCatalog } from "./messages/en/catalog";
import { enCommon } from "./messages/en/common";
import { enUi } from "./messages/en/ui";
import { jaCatalog } from "./messages/ja/catalog";
import { jaCommon } from "./messages/ja/common";
import { jaUi } from "./messages/ja/ui";
import { zhHans, type MessageBundle } from "./messages/zh-Hans";
import { zhHantCatalog } from "./messages/zh-Hant/catalog";
import { zhHantCommon } from "./messages/zh-Hant/common";
import { zhHantUi } from "./messages/zh-Hant/ui";

// Keep the source catalog for the synchronous fallback and API key validation.
// The first paint, password, registration and QR flows work with no extra fetch.
export const publicCatalogs: Record<UiLocale, Partial<MessageBundle>> = {
  "zh-Hans": zhHans,
  "zh-Hant": { ...zhHantCommon, ...zhHantCatalog, ...zhHantUi },
  ja: { ...jaCommon, ...jaCatalog, ...jaUi },
  en: { ...enCommon, ...enCatalog, ...enUi },
};

const loaders: Record<UiLocale, () => Promise<MessageBundle>> = {
  "zh-Hans": () => Promise.resolve(zhHans),
  "zh-Hant": () => import("./messages/zh-Hant").then(module => module.zhHant),
  ja: () => import("./messages/ja").then(module => module.ja),
  en: () => import("./messages/en").then(module => module.en),
};

const full = new Map<UiLocale, MessageBundle>([["zh-Hans", zhHans]]);
// A browser can cache a module failure. Keep the request stable until
// the user reloads the page, never loop on a missing module.
const requests = new Map<UiLocale, Promise<boolean>>();

export function messagesFor(locale: UiLocale): Partial<MessageBundle> {
  return full.get(locale) ?? publicCatalogs[locale] ?? zhHans;
}

export function catalogReady(locale: UiLocale): boolean {
  return full.has(locale);
}

// Each locale owns its request. A late response only populates that cache,
// never changes the selected language, user preference or active session.
export function loadAppCatalog(locale: UiLocale): Promise<boolean> {
  const current = requests.get(locale);
  if (current) return current;
  const request = loaders[locale]().then(catalog => {
    if (!catalog) return false;
    full.set(locale, catalog);
    return true;
  }).catch(() => false);
  requests.set(locale, request);
  return request;
}
