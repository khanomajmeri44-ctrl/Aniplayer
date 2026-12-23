import { describe, expect, it, vi } from "vitest";
import { UI_LOCALES, i18nStore, tNow } from "./index";
import { catalogReady, loadAppCatalog, publicCatalogs } from "./catalogs";
import { en } from "./messages/en";
import { ja } from "./messages/ja";
import { zhHans } from "./messages/zh-Hans";
import { zhHant } from "./messages/zh-Hant";

const full = { "zh-Hans": zhHans, "zh-Hant": zhHant, ja, en };

describe("translation loading", () => {
  it("keeps every boot, auth, API and QR message available before the first login", () => {
    expect(catalogReady("zh-Hans")).toBe(true);
    expect(catalogReady("en")).toBe(false);
    for (const locale of UI_LOCALES) {
      for (const [key, text] of Object.entries(full[locale])) {
        if (/^(app\.|login\.|detail\.qrPanel\.|api\.|jobs\.|identity\.|preferences\.)/.test(key)) {
          expect(publicCatalogs[locale][key as keyof typeof zhHans], locale + " " + key).toBe(text);
        }
      }
    }
    for (const locale of ["en", "ja", "zh-Hant"] as const) {
      expect(Object.keys(publicCatalogs[locale]).some(key => /^(set|acct|watch|agent)\./.test(key))).toBe(false);
    }
  });

  it("installs complete dictionaries once without changing the last selected language", async () => {
    const first = loadAppCatalog("en");
    expect(loadAppCatalog("en")).toBe(first);
    i18nStore.setLocale("ja", { persist: false });
    await first;
    expect(catalogReady("en")).toBe(true);
    expect(catalogReady("ja")).toBe(false);
    expect(i18nStore.locale).toBe("ja");
    for (const locale of UI_LOCALES) {
      await loadAppCatalog(locale);
      i18nStore.setLocale(locale, { persist: false });
      for (const [key, text] of Object.entries(full[locale])) {
        expect(tNow(key as keyof typeof zhHans)).toBe(text);
      }
    }
    i18nStore.setLocale("zh-Hans", { persist: false });
  });

  it("retains a failed request across retries until a clean reload", async () => {
    vi.resetModules();
    vi.doMock("./messages/en", () => { throw new Error("offline"); });
    const catalogs = await import("./catalogs");
    const failed = catalogs.loadAppCatalog("en");
    expect(await failed).toBe(false);
    expect(catalogs.loadAppCatalog("en")).toBe(failed);
    expect(catalogs.catalogReady("en")).toBe(false);
    expect(catalogs.publicCatalogs.en["app.boot.retry"]).toBe(en["app.boot.retry"]);
    vi.doUnmock("./messages/en");
    vi.resetModules();
    const reloaded = await import("./catalogs");
    expect(await reloaded.loadAppCatalog("en")).toBe(true);
    expect(reloaded.catalogReady("en")).toBe(true);
  });
});
