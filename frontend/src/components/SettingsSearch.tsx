import { Search, X } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useT } from "../i18n";
import { searchSettings, SETTINGS_TAB_LABELS, type SettingsSearchEntry, type SettingsTabKey } from "../lib/settingsSearch";
import { SettingsBetaBadge } from "./SettingsControls";

/** 设置搜索：跨页签索引 + 跳转锚点。搜索结果只展示当前账户有权限的页签。 */
export function SettingsSearchBox({ allowedTabs, onNavigate, isAdmin = false, acousticEnabled = false }: {
  allowedTabs: SettingsTabKey[];
  isAdmin?: boolean;
  acousticEnabled?: boolean;
  onNavigate: (entry: SettingsSearchEntry) => void;
}) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const t = useT();
  const rootRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listboxId = useId();
  const tabKey = allowedTabs.join("|");
  const results = useMemo(
    () => searchSettings(query, tabKey.split("|") as SettingsTabKey[], isAdmin, acousticEnabled, t).slice(0, 24),
    [t, query, tabKey, isAdmin, acousticEnabled],
  );
  const visible = open && query.trim().length > 0;

  useEffect(() => {
    setActive((current) => Math.min(current, Math.max(0, results.length - 1)));
  }, [results.length]);

  useEffect(() => {
    if (!visible) return undefined;
    const onPointerDown = (event: PointerEvent) => {
      if (event.target instanceof Node && rootRef.current?.contains(event.target)) return;
      setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    return () => document.removeEventListener("pointerdown", onPointerDown, true);
  }, [visible]);

  const navigate = (entry: SettingsSearchEntry | undefined) => {
    if (!entry) return;
    onNavigate(entry);
    setQuery("");
    setOpen(false);
    inputRef.current?.blur();
  };

  const move = (direction: 1 | -1) => {
    if (!results.length) return;
    setOpen(true);
    setActive((current) => (current + direction + results.length) % results.length);
  };

  // Keep keyboard order identical to the displayed ranking. Do not steal
  // slashes entered in URLs, prompts or an active dialog.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.key !== "/" || event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return;
      if (event.target instanceof Element && event.target.closest("input, textarea, select, [contenteditable], [role=textbox]")) return;
      if (document.querySelector('[aria-modal="true"], [role="dialog"], [role="listbox"]')) return;
      event.preventDefault();
      inputRef.current?.focus();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    if (visible) document.getElementById(`${listboxId}-${active}`)?.scrollIntoView({ block: "nearest" });
  }, [active, visible, listboxId]);

  return <div className="settings-search" ref={rootRef}>
    <div className={`settings-search-box${visible ? " open" : ""}`}>
      <Search size={17} aria-hidden="true" />
      <input
        ref={inputRef}
        type="search"
        value={query}
        placeholder={t("set.ssearch.aria")}
        aria-keyshortcuts="/"
        role="combobox"
        aria-expanded={visible}
        aria-controls={visible ? listboxId : undefined}
        aria-autocomplete="list"
        aria-activedescendant={visible && results[active] ? `${listboxId}-${active}` : undefined}
        aria-label={t("set.ssearch.aria")}
        onChange={(event) => { setQuery(event.target.value); setActive(0); setOpen(true); }}
        onFocus={() => { if (query.trim()) setOpen(true); }}
        onKeyDown={(event) => {
          if (event.nativeEvent.isComposing || event.keyCode === 229) return;
          if (event.key === "ArrowDown") { event.preventDefault(); move(1); }
          else if (event.key === "ArrowUp") { event.preventDefault(); move(-1); }
          else if (event.key === "Enter") { event.preventDefault(); navigate(results[active]); }
          else if (event.key === "Escape") { event.preventDefault(); setOpen(false); if (!query) inputRef.current?.blur(); else setQuery(""); }
        }}
      />
      {query ? <button type="button" className="settings-search-clear" aria-label={t("set.ssearch.clearAria")} onClick={() => { setQuery(""); setActive(0); inputRef.current?.focus(); }}><X size={15} /></button> : <kbd className="settings-search-hint" aria-hidden="true">/</kbd>}
    </div>
    {visible && <div className="settings-search-results" role="listbox" id={listboxId} aria-label={t("set.ssearch.resultsAria")}>
      <div className="settings-search-summary">{results.length ? t("set.ssearch.found", { count: results.length }) : t("set.ssearch.notFound", { query: query.trim() })}</div>
      {results.map((entry, index) => (
          <button
            key={`${entry.tab}-${entry.anchor}-${entry.title}`}
            id={`${listboxId}-${index}`}
            type="button"
            role="option"
            aria-selected={index === active}
            className={`settings-search-result${index === active ? " active" : ""}`}
            onMouseEnter={() => setActive(index)}
            onClick={() => navigate(entry)}
          >
            <span>
              <b>{t(entry.title)}<SettingsBetaBadge anchor={entry.anchor} /></b>
              {entry.matchedLabel && t(entry.matchedLabel) !== t(entry.title) && <small>{t(entry.matchedLabel)}</small>}
            </span>
            <em>{t(SETTINGS_TAB_LABELS[entry.tab])}</em>
          </button>
        ))}
      {results.length > 0 && <div className="settings-search-footer"><span>{t("set.ssearch.footerHelp")}</span></div>}
    </div>}
  </div>;
}
