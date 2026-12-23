import { Check, ChevronDown, Eye, EyeOff, Search } from "lucide-react";
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent, PropsWithChildren, ReactNode } from "react";
import { createPortal } from "react-dom";
import { SettingsHint } from "./SettingsHint";
import { useT } from "../i18n";
import { settingsBetaReason } from "../lib/settingsSearch";

export function SettingsBetaBadge({ anchor }: { anchor?: string }) {
  const t = useT();
  const reason = settingsBetaReason(anchor, t);
  return reason ? <span className="settings-beta-badge" title={reason}>Beta</span> : null;
}

export interface SettingsSelectOption {
  value: string;
  label: string;
  hint?: string;
  disabled?: boolean;
  betaAnchor?: string;
}

interface PopoverLayout {
  left: number;
  top: number;
  width: number;
  maxHeight: number;
  sheet: boolean;
}

const MOBILE_QUERY = "(max-width: 640px)";

/** 统一设置控件：自定义下拉面板，替代原生 select（原生弹层样式由系统决定，
 *  在玻璃界面里割裂且移动端可用性差）。支持搜索、键盘导航与移动端底部面板。 */
export function SettingsSelect({
  id,
  value,
  options,
  onChange,
  label,
  hint,
  ariaLabel,
  placeholder,
  disabled = false,
  searchable = false,
  className = "",
}: {
  id?: string;
  value: string;
  options: SettingsSelectOption[];
  onChange: (value: string) => void;
  label?: string;
  hint?: ReactNode;
  ariaLabel?: string;
  placeholder?: string;
  disabled?: boolean;
  searchable?: boolean;
  className?: string;
}) {
  const t = useT();
  const placeholderText = placeholder ?? t("set.ctrl.selectPlaceholder");
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [layout, setLayout] = useState<PopoverLayout>({ left: 0, top: 0, width: 260, maxHeight: 320, sheet: false });
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const labelId = useId();
  const listboxId = useId();
  const selected = options.find((option) => option.value === value);
  const betaReason = settingsBetaReason(selected?.betaAnchor, t);
  const shouldSearch = searchable || options.length > 8;

  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return options;
    return options.filter((option) => `${option.label} ${option.value} ${option.hint || ""}`.toLowerCase().includes(needle));
  }, [options, query]);

  const measure = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    if (window.matchMedia(MOBILE_QUERY).matches) {
      setLayout({ left: 10, top: 0, width: window.innerWidth - 20, maxHeight: 0, sheet: true });
      return;
    }
    const width = Math.min(Math.max(rect.width, 250), Math.min(430, window.innerWidth - 24));
    const left = Math.min(Math.max(12, rect.left), Math.max(12, window.innerWidth - width - 12));
    const spaceBelow = window.innerHeight - rect.bottom - 14;
    const spaceAbove = rect.top - 14;
    const maxHeight = Math.min(360, Math.max(170, Math.max(spaceBelow, spaceAbove) - 8));
    const placeAbove = spaceBelow < 220 && spaceAbove > spaceBelow;
    const top = placeAbove ? Math.max(12, rect.top - Math.min(maxHeight, spaceAbove) - 6) : rect.bottom + 6;
    setLayout({ left, top, width, maxHeight, sheet: false });
  }, []);

  const close = useCallback((focusTrigger = false) => {
    setOpen(false);
    setQuery("");
    if (focusTrigger) window.requestAnimationFrame(() => triggerRef.current?.focus());
  }, []);

  const openMenu = () => {
    setQuery("");
    setActive(Math.max(0, options.findIndex((option) => option.value === value)));
    setOpen(true);
  };

  useLayoutEffect(() => {
    if (!open) return undefined;
    measure();
    const onViewportChange = () => measure();
    window.addEventListener("scroll", onViewportChange, true);
    window.addEventListener("resize", onViewportChange);
    return () => {
      window.removeEventListener("scroll", onViewportChange, true);
      window.removeEventListener("resize", onViewportChange);
    };
  }, [measure, open]);

  useEffect(() => {
    if (!open) return undefined;
    const timer = window.setTimeout(() => {
      (shouldSearch ? searchRef.current : listRef.current)?.focus();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [open, shouldSearch]);

  useEffect(() => {
    if (!open) return undefined;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target instanceof Node ? event.target : null;
      if (!target) return;
      if (popoverRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      setOpen(false);
      setQuery("");
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    return () => document.removeEventListener("pointerdown", onPointerDown, true);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const row = listRef.current?.querySelector<HTMLElement>('[data-active="true"]');
    row?.scrollIntoView({ block: "nearest" });
  }, [active, open]);

  useEffect(() => {
    setActive((current) => Math.min(Math.max(current, 0), Math.max(0, visible.length - 1)));
  }, [visible.length]);

  const choose = (option: SettingsSelectOption) => {
    if (option.disabled) return;
    onChange(option.value);
    close(true);
  };

  const move = (direction: 1 | -1) => {
    if (!visible.length) return;
    let index = active;
    for (let step = 0; step < visible.length; step += 1) {
      index = (index + direction + visible.length) % visible.length;
      if (!visible[index]?.disabled) {
        setActive(index);
        return;
      }
    }
  };

  const onListKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      close(true);
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      move(1);
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      move(-1);
      return;
    }
    if (event.key === "Home") {
      event.preventDefault();
      setActive(0);
      return;
    }
    if (event.key === "End") {
      event.preventDefault();
      setActive(Math.max(0, visible.length - 1));
      return;
    }
    if (event.key === "Enter" && visible[active]) {
      // 中文输入法按 Enter 确认候选词时不当作选择(与 AgentPage 输入框同一守卫)。
      if (event.nativeEvent.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      choose(visible[active]);
    }
  };

  const popover = open ? createPortal(
    <>
      {layout.sheet && <div className="settings-select-backdrop" onPointerDown={() => close()} />}
      <div
        ref={popoverRef}
        className={`settings-select-popover${layout.sheet ? " sheet" : ""}`}
        style={layout.sheet
          ? { left: layout.left, right: layout.left, bottom: "max(10px, env(safe-area-inset-bottom))", maxHeight: "min(64dvh, 540px)" }
          : { left: layout.left, top: layout.top, width: layout.width, maxHeight: layout.maxHeight }}
        tabIndex={-1}
        onKeyDown={onListKeyDown}
      >
        {layout.sheet && <span className="settings-select-sheet-handle" aria-hidden="true" />}
        {shouldSearch && <label className="settings-select-search"><Search size={15} aria-hidden="true" /><input ref={searchRef} value={query} placeholder={t("set.ctrl.searchOptions")} role="combobox" aria-expanded="true" aria-autocomplete="list" aria-label={t("set.ctrl.searchOptionsAria")} aria-controls={listboxId} aria-activedescendant={visible[active] ? `${listboxId}-option-${active}` : undefined} onChange={(event) => { setQuery(event.target.value); setActive(0); }} /></label>}
        <div ref={listRef} id={listboxId} className="settings-select-list" role="listbox" aria-label={ariaLabel || label || t("set.ctrl.options")} aria-activedescendant={visible[active] ? `${listboxId}-option-${active}` : undefined} tabIndex={0}>
          {visible.length === 0 && <p className="settings-select-empty">{t("set.ctrl.noMatch")}</p>}
          {visible.map((option, index) => (
            <button
              key={option.value}
              id={`${listboxId}-option-${index}`}
              type="button"
              role="option"
              aria-selected={option.value === value}
              disabled={option.disabled}
              data-active={index === active}
              className={`settings-select-option${option.value === value ? " selected" : ""}${index === active ? " active" : ""}`}
              onMouseEnter={() => setActive(index)}
              onClick={() => choose(option)}
            >
              <span><b>{option.label}<SettingsBetaBadge anchor={option.betaAnchor} /></b>{option.hint && <small>{option.hint}</small>}</span>
              {option.value === value && <Check size={16} aria-hidden="true" />}
            </button>
          ))}
        </div>
      </div>
    </>,
    document.body,
  ) : null;

  return (
    <div id={id} data-setting-label={label} className={`settings-select${id ? " settings-anchor-block" : ""}${disabled ? " disabled" : ""}${className ? ` ${className}` : ""}`}>
      {label && <span className="settings-select-label"><span id={labelId}>{label}</span><SettingsHint label={label}>{hint}</SettingsHint></span>}
      <button
        ref={triggerRef}
        type="button"
        className={`settings-select-trigger${open ? " open" : ""}`}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listboxId : undefined}
        aria-label={ariaLabel || (!label ? placeholderText : undefined)}
        aria-description={betaReason ? `Beta · ${betaReason}` : undefined}
        aria-labelledby={!ariaLabel && label ? labelId : undefined}
        disabled={disabled}
        onClick={() => (open ? close() : openMenu())}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            if (!open) openMenu();
          }
        }}
      >
        <span className="settings-select-selection">
          <span className={`settings-select-value${selected ? "" : " placeholder"}`}>{selected?.label || placeholderText}</span>
          <SettingsBetaBadge anchor={selected?.betaAnchor} />
        </span>
        <ChevronDown size={17} className="settings-select-chevron" aria-hidden="true" />
      </button>
      {popover}
    </div>
  );
}

/** 少量互斥选项用分段控件，比下拉框少一次点击，选项状态始终可见。 */
export function SettingsSegmented<T extends string>({
  value,
  options,
  onChange,
  label,
  ariaLabel,
  hint,
  disabled = false,
}: {
  value: T;
  options: Array<{ value: T; label: ReactNode; disabled?: boolean }>;
  onChange: (value: T) => void;
  label?: string;
  ariaLabel?: string;
  hint?: ReactNode;
  disabled?: boolean;
}) {
  return (
    <div className="settings-segmented-field" data-setting-label={label}>
      {label && <span className="settings-segmented-label">{label}<SettingsHint label={label}>{hint}</SettingsHint></span>}
      <div className="settings-segmented" role="radiogroup" aria-label={ariaLabel || label}>
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={option.value === value}
            className={option.value === value ? "active" : ""}
            disabled={disabled || option.disabled}
            onClick={() => onChange(option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
    </div>
  );
}

export function SettingsField({ label, hint, children }: PropsWithChildren<{ label: string; hint?: ReactNode }>) {
  return <label className="settings-field" data-setting-label={label}><span>{label}<SettingsHint label={label}>{hint}</SettingsHint></span>{children}</label>;
}

/** 密码框自带独立显隐状态，避免同页多个密钥共用一个「眼睛」互相暴露。 */
export function SettingsSecretInput({ value, onChange, placeholder, disabled = false, ariaLabel }: {
  value?: string;
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  ariaLabel?: string;
}) {
  const t = useT();
  const placeholderText = placeholder ?? t("set.ctrl.secretPlaceholder");
  const [show, setShow] = useState(false);
  return <div className="secret-input">
    <input
      type={show ? "text" : "password"}
      value={value}
      placeholder={placeholderText}
      disabled={disabled}
      autoComplete="new-password"
      aria-label={ariaLabel}
      onChange={(event) => onChange(event.target.value)}
    />
    <button type="button" disabled={disabled} aria-label={show ? t("set.ctrl.hide") : t("set.ctrl.show")} title={show ? t("set.ctrl.hide") : t("set.ctrl.show")} onClick={() => setShow((current) => !current)}>
      {show ? <EyeOff size={17} /> : <Eye size={17} />}
    </button>
  </div>;
}

export function SettingsSecretField({ label, value, onChange, placeholder, hint }: {
  label: string;
  value?: string;
  onChange: (value: string) => void;
  placeholder?: string;
  hint?: ReactNode;
}) {
  return <SettingsField label={label} hint={hint}><SettingsSecretInput value={value} onChange={onChange} placeholder={placeholder} ariaLabel={label} /></SettingsField>;
}

/** 设置开关：整行可点，右侧统一 switch 造型。 */
export function SettingsToggle({ id, label, checked, onChange, hint, description, disabled = false }: {
  id?: string;
  label: string;
  checked: boolean;
  onChange: (value: boolean) => void;
  hint?: ReactNode;
  /** Critical notices and state stay visible even when help is closed. */
  description?: ReactNode;
  disabled?: boolean;
}) {
  const t = useT();
  const betaReason = settingsBetaReason(id, t);
  return <label id={id} data-setting-label={label} className={`settings-toggle${id ? " settings-anchor-block" : ""}${disabled ? " disabled" : ""}`}>
    <input type="checkbox" aria-label={label} aria-description={betaReason ? `Beta · ${betaReason}` : undefined} checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} />
    <span className="settings-toggle-text"><b>{label}<SettingsBetaBadge anchor={id} /><SettingsHint label={label}>{hint}</SettingsHint></b>{description && <small>{description}</small>}</span>
    <i className="settings-switch" aria-hidden="true" />
  </label>;
}
