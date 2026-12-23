import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, RefreshCw, Rss, Trash2 } from "lucide-react";
import { endpoints } from "../lib/api";
import type { ManualRssSubscription } from "../types";
import { GlassButton, Skeleton } from "./Ui";
import { useT } from "../i18n";
import { SettingsField } from "./SettingsControls";
import ManualRssFilterEditor from "./ManualRssFilterEditor";

const errorText = (reason: unknown) => reason instanceof Error ? reason.message : String(reason);

/** 手动 RSS 管理：编辑标题/字幕组/季度/过滤规则，或停止订阅（不删媒体/qB）。 */
export default function ManualRssManageList({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const t = useT();
  const list = useQuery({ queryKey: ["manual-rss-list"], queryFn: endpoints.manualRssList, staleTime: 0 });
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editGroup, setEditGroup] = useState("");
  const [editSeason, setEditSeason] = useState(1);
  const [editFilters, setEditFilters] = useState<string[]>([]);
  const [editFilterInput, setEditFilterInput] = useState("");
  const [deleteId, setDeleteId] = useState<number | null>(null);
  const [note, setNote] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["manual-rss-list"] });
    void queryClient.invalidateQueries({ queryKey: ["catalog"] });
    void queryClient.invalidateQueries({ queryKey: ["jobs"] });
  };

  const update = useMutation({
    mutationFn: ({ id, patch }: { id: number; patch: Parameters<typeof endpoints.manualRssUpdate>[1] }) => endpoints.manualRssUpdate(id, patch),
    onSuccess: () => {
      setEditingId(null);
      setNote({ kind: "ok", text: t("detail.rssManage.saved") });
      invalidate();
    },
    onError: (reason) => setNote({ kind: "err", text: errorText(reason) }),
  });

  const remove = useMutation({
    mutationFn: (id: number) => endpoints.manualRssDelete(id),
    onSuccess: (result) => {
      setDeleteId(null);
      if (editingId === result.rss_id) setEditingId(null);
      setNote({ kind: "ok", text: result.message || t("detail.rssManage.unsubscribed") });
      invalidate();
    },
    onError: (reason) => setNote({ kind: "err", text: errorText(reason) }),
  });

  const startEdit = (item: ManualRssSubscription) => {
    setEditingId(item.rss_id);
    setDeleteId(null);
    setEditTitle(item.title);
    setEditGroup(item.group_name);
    setEditSeason(item.season || 1);
    setEditFilters([...item.filters]);
    setEditFilterInput("");
    setNote(null);
  };

  const saveEdit = () => {
    if (!editingId || !editTitle.trim()) return;
    update.mutate({
      id: editingId,
      patch: {
        title: editTitle.trim(),
        group_name: editGroup.trim(),
        season: Math.max(1, Math.min(99, Number(editSeason) || 1)),
        filters: editFilters,
      },
    });
  };

  const items = list.data?.items || [];
  return <div className="manual-rss-manage">
    <div className="manual-rss-manage-head">
      <div><b>{t("detail.rssManage.title")}</b><small>{t("detail.rssManage.intro")}</small></div>
      <GlassButton disabled={list.isFetching} onClick={() => void list.refetch()}><RefreshCw size={15} className={list.isFetching ? "spin" : ""} />{list.isFetching ? t("detail.rssManage.refreshing") : t("detail.rssManage.refresh")}</GlassButton>
    </div>

    {list.isLoading && <Skeleton lines={5} />}
    {list.error && <div className="form-error" role="alert">{errorText(list.error)}</div>}
    {!list.isLoading && !list.error && items.length === 0 && <p className="manual-rss-manage-empty">{t("detail.rssManage.empty")}</p>}

    {items.map((item) => <article className="manual-rss-subscription" key={item.rss_id}>
      <div className="manual-rss-subscription-main">
        <span className="manual-rss-subscription-cover"><Rss size={20} />{item.cover && <img src={item.cover} alt="" loading="lazy" onError={(event) => event.currentTarget.remove()} />}</span>
        <div className="manual-rss-subscription-info">
          <b>{item.title}</b>
          <small>{t("detail.rssManage.metaLine", { group: item.group_name, season: item.season, host: item.source_host })}</small>
          <div className="filter-tags">{item.filters.map((filter) => <span className="manual-rss-filter-chip" key={filter}>{filter}</span>)}</div>
        </div>
        <div className="manual-rss-subscription-actions">
          <GlassButton disabled={update.isPending || remove.isPending} onClick={() => startEdit(item)}><Pencil size={15} />{t("detail.rssManage.edit")}</GlassButton>
          {deleteId === item.rss_id ? <>
            <GlassButton className="danger" disabled={remove.isPending} onClick={() => remove.mutate(item.rss_id)}><Trash2 size={15} />{remove.isPending ? t("detail.rssManage.cancelling") : t("detail.rssManage.confirmCancel")}</GlassButton>
            <GlassButton disabled={remove.isPending} onClick={() => setDeleteId(null)}>{t("detail.rssManage.back")}</GlassButton>
          </> : <GlassButton className="danger" disabled={update.isPending || remove.isPending} onClick={() => { setDeleteId(item.rss_id); setEditingId(null); setNote(null); }}><Trash2 size={15} />{t("detail.rssManage.unsubscribe")}</GlassButton>}
        </div>
      </div>
      {deleteId === item.rss_id && <p className="manual-rss-delete-note">{t("detail.rssManage.deleteNote", { title: item.title })}</p>}
      {editingId === item.rss_id && <div className="manual-rss-edit">
        <div className="settings-field-grid">
          <SettingsField label={t("detail.rssManage.titleLabel")}><input value={editTitle} maxLength={160} onChange={(event) => setEditTitle(event.target.value)} /></SettingsField>
          <SettingsField label={t("detail.rssManage.groupLabel")}><input value={editGroup} maxLength={120} placeholder={t("detail.rssManage.groupPlaceholder")} onChange={(event) => setEditGroup(event.target.value)} /></SettingsField>
          <SettingsField label={t("detail.rssManage.seasonLabel")}><input type="number" min="1" max="99" value={editSeason} onChange={(event) => setEditSeason(Number(event.target.value) || 1)} /></SettingsField>
        </div>
        <ManualRssFilterEditor filters={editFilters} onChange={setEditFilters} input={editFilterInput} onInputChange={setEditFilterInput} />
        <div className="manual-rss-edit-actions">
          <GlassButton disabled={update.isPending} onClick={() => setEditingId(null)}>{t("detail.rssManage.cancel")}</GlassButton>
          <GlassButton className="primary" disabled={!editTitle.trim() || update.isPending} onClick={saveEdit}>{update.isPending ? t("detail.rssManage.saving") : t("detail.rssManage.save")}</GlassButton>
        </div>
      </div>}
    </article>)}

    {note && <div className={note.kind === "ok" ? "success-note" : "form-error"} role="status">{note.text}</div>}
    <div className="manual-rss-actions"><GlassButton onClick={onClose}>{t("detail.rssManage.close")}</GlassButton></div>
  </div>;
}
