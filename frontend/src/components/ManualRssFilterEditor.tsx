import { Plus, X } from "lucide-react";
import { GlassButton } from "./Ui";
import { useT } from "../i18n";

export default function ManualRssFilterEditor({ filters, onChange, input, onInputChange, max = 16 }: {
  filters: string[];
  onChange: (filters: string[]) => void;
  input: string;
  onInputChange: (value: string) => void;
  max?: number;
}) {
  const t = useT();
  const add = () => {
    const value = input.trim();
    if (!value || filters.includes(value) || filters.length >= max) return;
    onChange([...filters, value]);
    onInputChange("");
  };
  return <div className="settings-field manual-rss-filter-field">
    <span>{t("detail.rssFilter.label", { max })}</span>
    <div className="filter-tags">{filters.map((filter) => <button key={filter} type="button" onClick={() => onChange(filters.filter((value) => value !== filter))}>{filter}<X size={13} /></button>)}</div>
    <div className="filter-input">
      <input value={input} placeholder={t("detail.rssFilter.placeholder")} onChange={(event) => onInputChange(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); add(); } }} />
      <GlassButton type="button" disabled={filters.length >= max || !input.trim()} onClick={add}><Plus size={16} />{t("detail.rssFilter.add")}</GlassButton>
    </div>
    <small className="settings-field-hint">{t("detail.rssFilter.hint")}</small>
  </div>;
}
