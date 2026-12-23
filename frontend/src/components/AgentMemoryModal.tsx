import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Brain, Plus, Trash2, X } from "lucide-react";
import type { MessageKey } from "../i18n";
import { useT } from "../i18n";
import { formatLocaleDate } from "../i18n/date";
import type { AgentUserMemoryCategory } from "../types";
import { endpoints } from "../lib/api";
import { Skeleton } from "./Ui";
import "./AgentMemoryModal.css";

const DEFAULT_CATEGORIES: Array<{ value: AgentUserMemoryCategory; labelKey: MessageKey }> = [
  { value: "preference", labelKey: "agent.memory.cat.preference" },
  { value: "taste", labelKey: "agent.memory.cat.taste" },
  { value: "goal", labelKey: "agent.memory.cat.goal" },
  { value: "fact", labelKey: "agent.memory.cat.fact" },
  { value: "context", labelKey: "agent.memory.cat.context" },
];

const CATEGORY_LABEL_KEYS = Object.fromEntries(
  DEFAULT_CATEGORIES.map(item => [item.value, item.labelKey]),
) as Record<string, MessageKey>; // 服务端 categories 键为动态字符串（AgentUserMemoryCategory 之外亦可返回）

function formatDate(timestamp: number): string {
  if (!timestamp) return "";
  try {
    return formatLocaleDate(timestamp * 1000, { month: "2-digit", day: "2-digit" });
  } catch {
    return "";
  }
}

export function AgentMemoryModal({ owner, open, onClose }: { owner?: string; open: boolean; onClose: () => void }) {
  const t = useT();
  const client = useQueryClient();
  const [content, setContent] = useState("");
  const [category, setCategory] = useState<AgentUserMemoryCategory>("preference");
  const [confirmClear, setConfirmClear] = useState(false);

  const memoryQuery = useQuery({
    queryKey: ["agent-user-memory", owner],
    queryFn: () => endpoints.agentUserMemory(),
    enabled: open,
    staleTime: 15_000,
  });

  const addMutation = useMutation({
    mutationFn: (payload: { content: string; category: AgentUserMemoryCategory }) =>
      endpoints.addAgentUserMemory(payload),
    onSuccess: data => {
      client.setQueryData(["agent-user-memory", owner], data);
      setContent("");
      setConfirmClear(false);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (memoryId: string) => endpoints.deleteAgentUserMemory(memoryId),
    onSuccess: data => {
      client.setQueryData(["agent-user-memory", owner], data);
      setConfirmClear(false);
    },
  });

  const clearMutation = useMutation({
    mutationFn: () => endpoints.clearAgentUserMemory(),
    onSuccess: data => {
      client.setQueryData(["agent-user-memory", owner], data);
      setConfirmClear(false);
    },
  });

  useEffect(() => {
    if (!open) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const entries = memoryQuery.data?.entries || [];
  const limit = memoryQuery.data?.limit || 40;
  const maxChars = memoryQuery.data?.max_content_chars || 180;
  const serverCategories = memoryQuery.data?.categories;
  const mutationError = addMutation.error || deleteMutation.error || clearMutation.error || memoryQuery.error;

  function submitAdd(event: React.FormEvent) {
    event.preventDefault();
    const cleaned = content.trim();
    if (!cleaned || addMutation.isPending) return;
    addMutation.mutate({ content: cleaned, category });
  }

  return (
    <div
      className="agent-memory-backdrop"
      role="presentation"
      onClick={event => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="agent-memory-modal" role="dialog" aria-modal="true" aria-labelledby="agent-memory-title">
        <header className="agent-memory-header">
          <div className="agent-memory-title-wrap">
            <Brain size={20} />
            <h2 id="agent-memory-title">{t("agent.memory.title")}</h2>
            <span className="agent-memory-badge">{entries.length} / {limit}</span>
          </div>
          <button type="button" className="agent-memory-close" aria-label={t("agent.memory.close")} onClick={onClose}>
            <X size={18} />
          </button>
        </header>

        <p className="agent-memory-desc">
          {t("agent.memory.desc")}
        </p>

        <form className="agent-memory-form" onSubmit={submitAdd}>
          <select
            aria-label={t("agent.memory.categoryLabel")}
            value={category}
            onChange={event => setCategory(event.target.value as AgentUserMemoryCategory)}
          >
            {DEFAULT_CATEGORIES.map(item => (
              <option key={item.value} value={item.value}>{t(item.labelKey)}</option>
            ))}
          </select>
          <input
            aria-label={t("agent.memory.contentLabel")}
            maxLength={maxChars}
            placeholder={t("agent.memory.contentPlaceholder")}
            value={content}
            onChange={event => setContent(event.target.value)}
          />
          <button type="submit" disabled={!content.trim() || addMutation.isPending}>
            <Plus size={15} />
            {addMutation.isPending ? t("agent.memory.saving") : t("agent.memory.add")}
          </button>
        </form>

        {mutationError && (
          <p className="agent-memory-error" role="alert">
            {mutationError instanceof Error ? mutationError.message : t("agent.memory.operationFailed")}
          </p>
        )}

        <div className="agent-memory-list" aria-label={t("agent.memory.listLabel")}>
          {memoryQuery.isLoading && <Skeleton lines={3} />}
          {!memoryQuery.isLoading && entries.length === 0 && (
            <div className="agent-memory-empty">
              {t("agent.memory.empty")}
            </div>
          )}
          {entries.map(entry => (
            <article key={entry.id} className="agent-memory-item">
              <div className="agent-memory-item-body">
                <div className="agent-memory-item-meta">
                  <span className="agent-memory-cat">{(serverCategories && serverCategories[entry.category]) || t(CATEGORY_LABEL_KEYS[entry.category])}</span>
                  <span>{formatDate(entry.updated_at || entry.created_at)}</span>
                </div>
                <p className="agent-memory-item-text">{entry.content}</p>
              </div>
              <button
                type="button"
                className="agent-memory-delete"
                aria-label={t("agent.memory.deleteAria", { content: entry.content })}
                disabled={deleteMutation.isPending}
                onClick={() => deleteMutation.mutate(entry.id)}
              >
                <Trash2 size={15} />
              </button>
            </article>
          ))}
        </div>

        <footer className="agent-memory-footer">
          <span>{t("agent.memory.footerNote")}</span>
          {entries.length > 0 && (
            <div className="agent-memory-clear-group">
              {confirmClear ? (
                <>
                  <button
                    type="button"
                    className="agent-memory-clear-btn confirm"
                    disabled={clearMutation.isPending}
                    onClick={() => clearMutation.mutate()}
                  >
                    {clearMutation.isPending ? t("agent.memory.clearing") : t("agent.memory.confirmClear")}
                  </button>
                  <button
                    type="button"
                    className="agent-memory-cancel-btn"
                    onClick={() => setConfirmClear(false)}
                  >
                    {t("agent.memory.cancel")}
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="agent-memory-clear-btn"
                  onClick={() => setConfirmClear(true)}
                >
                  {t("agent.memory.clearAll")}
                </button>
              )}
            </div>
          )}
        </footer>
      </div>
    </div>
  );
}
