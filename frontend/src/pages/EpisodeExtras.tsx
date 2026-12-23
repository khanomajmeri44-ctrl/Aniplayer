import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, Disc3, Film, Layers3, Play } from "lucide-react";
import { Modal } from "../components/Ui";
import { api, ApiError } from "../lib/api";
import { useT, type MessageKey } from "../i18n";
import "./episodeExtras.css";

type Extra = {
  id: string; name: string; group: string; audio: boolean;
  album: string; size: number; duration: number;
};

// categories 是分组排序与后端分组名的匹配基准(逻辑值, 不翻译);
// 已知中文名在渲染时经 GROUP_LABEL_KEYS 解析为四语文案, 其余原样显示。
const categories = ["PV / CM", "OP / ED", "CD", "声音特典", "菜单", "其他特典"];
const GROUP_LABEL_KEYS: Record<string, MessageKey> = {
  "声音特典": "detail.extras.groupSound",
  "菜单": "detail.extras.groupMenu",
  "其他特典": "detail.extras.groupOther",
};
const featured = new Set(["OVA", "OAD", "SP"]);

function groupLabel(name: string, translate: (key: MessageKey) => string): string {
  const key = GROUP_LABEL_KEYS[name];
  return key ? translate(key) : name;
}

function metadata(row: Extra) {
  const seconds = Math.floor(row.duration);
  return [
    row.album, row.name.split(".").pop()?.toUpperCase(),
    seconds > 0 ? Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0") : "",
    row.size < 1048576 ? Math.ceil(row.size / 1024) + " KB" : (row.size / 1048576).toFixed(1) + " MB",
  ].filter(Boolean).join(" · ");
}

function Preview({ row, url, close }: { row: Extra; url: string; close: () => void }) {
  const t = useT();
  const video = useRef<HTMLVideoElement>(null);
  const audio = useRef<HTMLAudioElement>(null);
  useEffect(() => {
    const media = audio.current ?? video.current;
    return () => { if (media && !media.isConnected) media.pause(); };
  }, []);
  const [status, setStatus] = useState<"direct" | "converting" | "ready" | "error">("direct");
  useEffect(() => {
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape" && !document.fullscreenElement) close(); };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [close]);

  const [convert, setConvert] = useState(false);
  useEffect(() => {
    const element = video.current;
    if (!convert || !element) return;
    const controller = new AbortController();
    const { signal } = controller;
    let release: (() => void) | undefined;
    const failed = () => { if (!signal.aborted) setStatus("error"); };
    void import("./watch/browserClientTranscode").then(async ({ openBrowserClientTranscode }) => {
      if (signal.aborted) return;
      const player = await openBrowserClientTranscode({
        video: element, url, duration: row.duration, start: 0, signal, failed,
        attach: (source) => { if (!signal.aborted) element.src = source; },
      });
      if (signal.aborted) player.close();
      else release = () => player.close();
    }).catch(failed);
    return () => { controller.abort(); release?.(); };
  }, [convert, row.duration, url]);

  return <Modal title={row.group} onClose={close} className="bonus-player">
    {row.audio ? <><Disc3 aria-hidden="true" size={54} /><audio ref={audio} controls autoPlay src={url} onError={() => setStatus("error")} /></>
      : <video ref={video} controls playsInline autoPlay src={convert ? undefined : url}
        onCanPlay={() => setStatus("ready")} onError={() => {
          if (!convert && row.duration > 0) { setStatus("converting"); setConvert(true); }
          else setStatus("error");
        }} />}
    <strong>{row.name}</strong><small>{metadata(row)}</small>
    {status === "converting" && <p role="status">{t("detail.extras.preparingPlayback")}</p>}
    {status === "error" && <p role="alert">{t("detail.extras.playFailed")}</p>}
    <a href={url} download={row.name}>{t("detail.extras.downloadOriginal")}</a>
  </Modal>;
}

export function EpisodeExtras({ itemId, userId }: { itemId: number; userId: string }) {
  const t = useT();
  const base = "/api/v1/library/" + itemId + "/extras";
  const { data, isError, error, refetch } = useQuery({
    queryKey: ["episode-extras", userId, itemId],
    queryFn: ({ signal }) => api<{ items: Extra[] }>(base, { signal }),
    staleTime: 30000, retry: false,
  });
  const [active, setActive] = useState("");
  const [selected, select] = useState<Extra | null>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const rows = data?.items ?? [];
  if (!rows.length && error instanceof ApiError && [401, 403, 404].includes(error.status)) return null;
  if (!rows.length) return isError ? <button type="button" className="bonus-retry" onClick={() => void refetch()}>{t("detail.extras.retryLoad")}</button> : null;
  const specials = rows.filter((row) => featured.has(row.group));
  const clips = rows.filter((row) => !featured.has(row.group));
  const available = new Set(clips.map((row) => row.group));
  const groups = [...new Set([...categories, ...available])].filter((name) => available.has(name));
  const current = groups.includes(active) ? active : groups[0];
  const renderRow = (row: Extra) => <button type="button" className="bonus-row" key={row.id}
    onClick={(event) => { trigger.current = event.currentTarget; select(row); }}>
    <span className="bonus-icon">{row.audio ? <Disc3 size={20} /> : <Film size={18} />}</span>
    <span><strong title={row.name}>{row.name}</strong><small>{metadata(row)}</small></span>
    <Play size={16} aria-hidden="true" />
  </button>;
  return <>
    {specials.length > 0 && <div className="bonus-specials"><h3>{t("detail.extras.specials")}</h3>{specials.map(renderRow)}</div>}
    {clips.length > 0 && <details className="bonus-drawer">
      <summary><Layers3 size={17} /><strong>{t("detail.extras.title")}</strong>
        <span>{groups.map((group) => groupLabel(group, t)).join(" · ")}</span><small>{t("detail.extras.itemCount", { count: clips.length })}</small><ChevronDown size={16} />
      </summary>
      {groups.length > 1 && <div className="bonus-groups" role="group" aria-label={t("detail.extras.groupsAria")}>
        {groups.map((group) => <button type="button" key={group} aria-pressed={group === current}
          onClick={() => setActive(group)}>{groupLabel(group, t)} <small>{clips.filter((r) => r.group === group).length}</small></button>)}
      </div>}
      <div className="bonus-list" key={current}>{clips.filter((row) => row.group === current).map(renderRow)}</div>
    </details>}
    {selected && <Preview row={selected} url={base + "/" + selected.id} close={() => { select(null); trigger.current?.focus(); }} />}
  </>;
}
