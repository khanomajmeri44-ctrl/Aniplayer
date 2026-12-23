import { useEffect, useState, type ReactNode } from "react";
import { RenderedLocale, useLocale, useT, type UiLocale } from "../i18n";
import { catalogReady, loadAppCatalog } from "../i18n/catalogs";
import "./appMessages.css";

type View = { shown: UiLocale | null; failed: UiLocale | null };

// A late account preference must not hide, replace or pause a mounted player.
// Keep the last complete UI until the selected language is ready. Public
// screens and API headers continue to use the requested locale immediately.
export function AppMessages({ children }: { children: ReactNode }) {
  const locale = useLocale();
  const t = useT();
  const [view, setView] = useState<View>(() => ({ shown: catalogReady(locale) ? locale : null, failed: null }));
  useEffect(() => {
    let active = true;
    void loadAppCatalog(locale).then(ok => {
      if (!active) return;
      setView(previous => {
        const shown = ok ? locale : previous.shown;
        const failed = ok ? null : locale;
        return previous.shown === shown && previous.failed === failed ? previous : { shown, failed };
      });
    });
    return () => { active = false; };
  }, [locale]);

  const shown = catalogReady(locale) ? locale : view.shown;
  const failed = view.failed === locale;
  const retry = <button className="glass-button primary" onClick={() => window.location.reload()}>{t("app.boot.retry")}</button>;
  if (!shown) {
    if (failed) {
      return (
        <div className="boot-error" role="alert">
          <div className="boot-error-card"><h1>{t("app.boot.languageUnavailable")}</h1>{retry}</div>
        </div>
      );
    }
    return <div className="boot-screen" role="status" aria-label={t("app.boot.loading")}><span className="boot-brand">AniPlayer</span></div>;
  }
  return (
    <>
      <RenderedLocale value={shown}>{children}</RenderedLocale>
      {failed && (
        <div role="alert" className="app-language-notice">
          <p>{t("app.boot.languageUnavailable")}</p>
          {retry}
          <button className="glass-button" onClick={() => setView({ shown, failed: null })}>{t("app.boot.dismiss")}</button>
        </div>
      )}
    </>
  );
}
