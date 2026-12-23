import { AgentBalance } from "../components/AgentBudget";
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type CSSProperties } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, ArrowUpRight, Brain, Check, Compass, Copy, History, ImagePlus, Library, LoaderCircle, MessageSquarePlus, PanelLeftClose, Search, Sparkles, Square, X } from "lucide-react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { tNow, useT } from "../i18n";
import type { Preferences, User } from "../types";
import { catalogQueryKey } from "../lib/catalogQuery";
import { endpoints } from "../lib/api";
import { clientActionKey } from "../lib/actionKey";
import { parseThemeFromChat, stripThemeContractForDisplay, themeStore } from "../lib/theme";
import { agentRunActive, formatAgentThreadTime, formatAgentTokenUsage, formatAgentUsageTooltip, mergeAgentMessages } from "../lib/agentChat";
import { AGENT_IMAGE_LIMIT, canAttachAgentImages, compressAgentImage, extractClipboardImages } from "../lib/agentImages";
import { copyImageFromSrc, copyText } from "../lib/clipboard";
import { extractCopyableResources } from "../lib/agentResources";
import { jobsQueryOptions } from "../lib/jobsQuery";
import { AgentActivity, AgentApprovals } from "../components/AgentParts";
import { AgentJobProgress } from "../components/AgentJobProgress";
import { AgentMemoryModal } from "../components/AgentMemoryModal";
import { AgentUiArtifactList } from "../components/agentUi/AgentUiRenderer";
import type { AgentUiActionHandlers } from "../components/agentUi/actions";
import AgentMarkdown from "../components/AgentMarkdown";
import { EmptyState, GlassButton, Skeleton } from "../components/Ui";
import "../agent.css";

export { clientActionKey } from "../lib/actionKey";
export { formatAgentThreadTime } from "../lib/agentChat";

export function shouldRestoreRecentAgent(allowed: boolean, currentRunId: string, recentCount: number): boolean {
  return allowed && !currentRunId && recentCount > 0;
}

// 静态展示数据表只存文案键，渲染时经 t() 解析（prompt 亦会展示于 tooltip 与输入框草稿）。
const suggestions = [
  { icon: Sparkles, titleKey: "agent.welcome.suggestFind.title", promptKey: "agent.welcome.suggestFind.prompt" },
  { icon: Compass, titleKey: "agent.welcome.suggestSimilar.title", promptKey: "agent.welcome.suggestSimilar.prompt" },
  { icon: Library, titleKey: "agent.welcome.suggestLibrary.title", promptKey: "agent.welcome.suggestLibrary.prompt" },
  { icon: Search, titleKey: "agent.welcome.suggestCompare.title", promptKey: "agent.welcome.suggestCompare.prompt" },
] as const;

export default function AgentPage(props: { user: User; onPreferences: (patch: Partial<Preferences>) => void }) {
  return <AgentSession key={props.user.id} {...props} />;
}

function AgentSession({ user, onPreferences }: { user: User; onPreferences: (patch: Partial<Preferences>) => void }) {
  const t = useT();
  const allowed = user.is_admin || user.permissions.includes("agent.use");
  const navigate = useNavigate();
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const threadId = params.get("thread") || "";
  const [sidebar, setSidebar] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const [historySearch, setHistorySearch] = useState("");
  const [drafts, setDrafts] = useState<Record<string,string>>({});
  const draft = drafts[threadId] || "";
  const [confirmed, setConfirmed] = useState<string[]>([]);
  const [appliedThemeIds, setAppliedThemeIds] = useState<string[]>([]);
  const themeSnapshot = useSyncExternalStore(
    (listener) => themeStore.subscribe(listener),
    () => themeStore.snapshot,
  );
  const [copied, setCopied] = useState("");
  const [copiedKey, setCopiedKey] = useState("");
  const [notice, setNotice] = useState("");
  const [atBottom, setAtBottom] = useState(true);
  const transcript = useRef<HTMLDivElement>(null);
  const composer = useRef<HTMLTextAreaElement>(null);
  const historyButton = useRef<HTMLButtonElement>(null);
  const historyInput = useRef<HTMLInputElement>(null);
  const sidebarPanel = useRef<HTMLElement>(null);
  const restoreHistoryFocus = useRef(false);
  const sendLock = useRef(false);
  const retryRequest = useRef<{ content: string; thread: string; key: string; images: string[] } | null>(null);
  const threads = useQuery({ queryKey: ["agent-threads", user.id], queryFn: endpoints.agentThreads, enabled: allowed, staleTime: 60_000 });
  const recentRuns = useQuery({ queryKey: ["agent-runs", user.id], queryFn: () => endpoints.agentRuns(100), enabled: allowed, staleTime: 3_000, refetchInterval: 5_000 });
  const thread = useQuery({ queryKey: ["agent-thread", user.id, threadId], queryFn: () => endpoints.agentThread(threadId), enabled: allowed && !!threadId, staleTime: 0 });
  const latest = thread.data?.latest_run;
  const recent = recentRuns.data?.runs.find(run => run.thread_id === threadId);
  const seedRun = recent && (!latest || recent.created_at >= latest.created_at) ? recent : latest;
  const runQuery = useQuery({ queryKey: ["agent-run", user.id, seedRun?.id || ""], queryFn: () => endpoints.agentRun(seedRun!.id), enabled: allowed && !!seedRun,
    refetchInterval: query => agentRunActive(query.state.data?.run) || !query.state.data ? ((query.state.data?.run?.result?.stream_answer || query.state.data?.run?.result?.ui_stream?.arguments) ? 900 : 1_500) : false });
  const run = runQuery.data?.run || seedRun;
  const visionQuery = useQuery({ queryKey: ["agent-vision", user.id], queryFn: endpoints.agentVision, enabled: allowed, staleTime: 60_000 });
  const jobsQuery = useQuery({ ...jobsQueryOptions(user.id, client), refetchInterval: false });
  const visionOk = canAttachAgentImages(visionQuery.data);
  const [attachments, setAttachments] = useState<Record<string, string[]>>({});
  const pendingImages = attachments[threadId] ?? [];
  function setPendingImages(update: (images: string[]) => string[]) {
    setAttachments(current => ({ ...current, [threadId]: update(current[threadId] ?? []) }));
  }
  const currentThread = useRef<string | null>(null);
  useLayoutEffect(() => {
    currentThread.current = threadId;
    return () => { currentThread.current = null; };
  }, [threadId]);
  const [imageError, setImageError] = useState("");
  const [draggingImages, setDraggingImages] = useState(false);
  const activeElsewhere = recentRuns.data?.runs.find(value => value.thread_id !== threadId && agentRunActive(value));
  const messages = mergeAgentMessages(thread.data?.messages || [], run);
  const send = useMutation({
    mutationFn: (request: { content: string; thread: string; key: string; images: string[] }) => endpoints.agentSearch(request.content, request.thread, request.key, true, request.images),
    onSuccess: (payload, request) => {
      const id = payload.thread_id || payload.run.thread_id;
      setDrafts(current => ({ ...current, [request.thread]: "" }));
      setAttachments(current => current[request.thread] === request.images
        ? { ...current, [request.thread]: [] } : current);
      retryRequest.current = null;
      client.setQueryData(["agent-run", user.id, payload.run.id], { ok: true, run: payload.run });
      client.setQueryData(["agent-runs", user.id], (current: { runs?: typeof payload.run[] } | undefined) => ({ ok: true, runs: [payload.run, ...(current?.runs || []).filter(value => value.id !== payload.run.id)] }));
      if (currentThread.current === request.thread) setParams({ thread: id }, { replace: !request.thread });
      void client.invalidateQueries({ queryKey: ["agent-thread", user.id, id] });
      void client.invalidateQueries({ queryKey: ["agent-threads", user.id] });
      void client.invalidateQueries({ queryKey: ["jobs"] });
      setAtBottom(true);
    },
    onSettled: () => { sendLock.current = false; },
  });
  const cancel = useMutation({ mutationFn: endpoints.cancelAgentRun, onSuccess: payload => {
    client.setQueryData(["agent-run", user.id, payload.run.id], payload);
    void client.invalidateQueries({ queryKey: ["agent-runs", user.id] });
    void client.invalidateQueries({ queryKey: ["jobs"] });
    setNotice(agentRunActive(payload.run) ? tNow("agent.notice.stopRequested") : tNow("agent.notice.stopped"));
  } });
  const interject = useMutation({
    mutationFn: ({ runId, content }: { runId: string; content: string }) => endpoints.interjectAgentRun(runId, content),
    onSuccess: (payload, request) => {
      const id = payload.run.thread_id;
      setDrafts(current => current[id]?.trim() === request.content ? { ...current, [id]: "" } : current);
      void client.invalidateQueries({ queryKey: ["agent-run", user.id, request.runId] });
      void client.invalidateQueries({ queryKey: ["agent-thread", user.id, id] });
      if (currentThread.current !== id) return;
      setAtBottom(true);
      setNotice(tNow("agent.notice.interjectSent"));
    },
  });
  const confirm = useMutation({ mutationFn: ({ runId, proposalId }: { runId: string; proposalId: string }) => endpoints.confirmAgentAction(runId, proposalId), onSuccess: (_payload, request) => {
    setConfirmed(current => [...current, request.proposalId]);
    setNotice(tNow("agent.notice.jobSubmitted"));
    void client.invalidateQueries({ queryKey: ["jobs"] });
  } });
  const busy = send.isPending || agentRunActive(run);
  const runId = run?.id;
  const runStatus = run?.status;
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    // 当前进展的秒表: 事件间隔可能长达数十秒, 本地计时让面板始终保持跳动。
    if (!busy) { setElapsed(0); return; }
    const started = Date.now();
    const timer = window.setInterval(() => setElapsed(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [busy, runId]);
  const liveLog = (run?.result?.log || []).filter(line => line.kind !== "think");
  const liveStages = (run?.result?.log || []).filter(line => line.kind === "stage" || line.kind === "steering");
  const lastLive = liveLog.at(-1);
  const elapsedLabel = elapsed >= 60 ? t("agent.working.elapsedMinSec", { min: Math.floor(elapsed / 60), sec: elapsed % 60 }) : elapsed > 0 ? t("agent.working.elapsedSec", { sec: elapsed }) : "";
  useEffect(() => {
    if (!threadId || !runId || !runStatus || ["queued", "planning", "researching", "composing"].includes(runStatus)) return;
    void client.invalidateQueries({ queryKey: ["agent-thread", user.id, threadId] });
    void client.invalidateQueries({ queryKey: ["agent-threads", user.id] });
    void client.invalidateQueries({ queryKey: ["agent-balance", user.id] });
    if (runStatus === "completed") {
      void client.invalidateQueries({ queryKey: catalogQueryKey(user.id) });
      void client.invalidateQueries({ queryKey: ["episode-media", String(user.id)], refetchType: "none" });
    }
  }, [runId, runStatus, threadId, client, user.id]); // terminal transition, not polling payload identity
  useLayoutEffect(() => {
    if (!atBottom || !transcript.current) return;
    // 欢迎屏（无会话）绝不干预滚动：欢迎内容高于视口时，滚近底部会把
    // atBottom 置真，旧逻辑随即强制 scrollTop=0 拽回顶部，形成下滑
    // 抽搐循环（矮窗口必现）。
    if (!threadId && !send.isPending) return;
    transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [
    messages.length,
    run?.status,
    run?.result?.log?.length,
    run?.result?.stream_answer?.length,
    run?.result?.ui?.length,
    run?.result?.ui_stream?.arguments?.length,
    send.isPending,
    threadId,
    atBottom,
  ]);
  // 输入框动态高度：默认保持紧凑单行，随输入/换行平滑增高至上限。
  useLayoutEffect(() => {
    const el = composer.current;
    if (!el) return;
    el.style.height = "auto";
    const maxPx = 160;
    const nextHeight = Math.min(Math.max(el.scrollHeight, 24), maxPx);
    el.style.height = `${nextHeight}px`;
    el.style.overflowY = el.scrollHeight > maxPx ? "auto" : "hidden";
  }, [draft, threadId]);
  // 进入欢迎屏（新对话/退出会话）时一次性回到顶部，与随帧滚动解耦。
  useEffect(() => {
    if (!threadId && transcript.current) transcript.current.scrollTop = 0;
  }, [threadId]);
  useEffect(() => {
    if (!sidebar) {
      if (restoreHistoryFocus.current) {
        restoreHistoryFocus.current = false;
        historyButton.current?.focus();
      }
      return;
    }
    const mobile = window.matchMedia("(max-width: 760px)");
    const onLayoutChange = () => { if (!mobile.matches) setSidebar(false); };
    const focusable = () => Array.from(sidebarPanel.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input') || []);
    focusable()[0]?.focus();
    const listener = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeSidebar();
      }
      if (event.key === "Tab" && mobile.matches) {
        const controls = focusable();
        const first = controls[0], last = controls.at(-1);
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
      }
    };
    window.addEventListener("keydown", listener);
    mobile.addEventListener("change", onLayoutChange);
    return () => {
      window.removeEventListener("keydown", listener);
      mobile.removeEventListener("change", onLayoutChange);
    };
  }, [sidebar]);
  function closeSidebar() {
    restoreHistoryFocus.current = true;
    setSidebar(false);
  }
  function selectThread(id: string) {
    if (send.isPending) return;
    setParams(id ? { thread: id } : {});
    if (sidebar) closeSidebar();
    setAtBottom(true); setNotice(""); send.reset(); setImageError(""); interject.reset(); cancel.reset(); confirm.reset();
  }
  async function addImages(files: FileList | File[] | null) {
    const list = files ? Array.from(files) : [];
    if (!list.length) return;
    setImageError("");
    const room = AGENT_IMAGE_LIMIT - pendingImages.length;
    if (room <= 0) { setImageError(tNow("agent.error.imageLimit", { max: AGENT_IMAGE_LIMIT })); return; }
    try {
      const compressed = await Promise.all(list.slice(0, room).map(file => compressAgentImage(file)));
      setPendingImages(current => [...current, ...compressed].slice(0, AGENT_IMAGE_LIMIT));
    } catch (err) {
      setImageError(err instanceof Error ? err.message : tNow("agent.error.imageProcess"));
    }
  }
  function handleImageTransfer(data: DataTransfer | null | undefined, preventDefault?: () => void) {
    const pasted = extractClipboardImages(data);
    if (!pasted.length) return false;
    if (preventDefault) preventDefault();
    if (!visionOk) {
      setNotice(tNow("agent.notice.visionDisabled"));
      return true;
    }
    if (agentRunActive(run)) {
      setNotice(tNow("agent.notice.interjectImageUnsupported"));
      return true;
    }
    void addImages(pasted);
    return true;
  }
  function submit() {
    const rawContent = draft.trim();
    if (Array.from(rawContent).length > 4000) {
      setNotice(tNow("agent.notice.messageTooLong"));
      return;
    }
    const images = visionOk ? pendingImages : [];
    if ((!rawContent && images.length === 0) || sendLock.current || !allowed) return;
    if (agentRunActive(run) && !send.isPending) {
      if (!rawContent || interject.isPending || !run?.id) return;
      setAtBottom(true); setNotice("");
      interject.mutate({ runId: run.id, content: rawContent });
      return;
    }
    if (busy) return;
    const content = rawContent || tNow("agent.chat.imageFallbackPrompt");
    const previous = retryRequest.current;
    const request = previous && previous.content === content && previous.thread === threadId
      && previous.images.length === images.length && previous.images.every((value, i) => value === images[i])
      ? previous : { content, thread: threadId, key: clientActionKey(), images };
    retryRequest.current = request;
    sendLock.current = true;
    setAtBottom(true); setNotice("");
    send.mutate(request);
  }
  function sendAgentMessage(rawContent: string) {
    const content = rawContent.trim();
    if (!content || !allowed) return;
    if (busy || sendLock.current) {
      setNotice(tNow("agent.notice.busy"));
      return;
    }
    sendLock.current = true;
    setAtBottom(true); setNotice("");
    send.mutate({ content, thread: threadId, key: clientActionKey(), images: [] });
  }
  const uiHandlers: AgentUiActionHandlers = {
    onNavigate: path => navigate(path),
    onSend: sendAgentMessage,
    onNotice: message => setNotice(message),
  };
  if (!allowed) return <EmptyState title={t("agent.denied.title")} body={t("api.forbidden")} />;
  const error = send.error || cancel.error || interject.error || confirm.error || thread.error || runQuery.error;
  const history = (threads.data?.threads || []).filter(value => `${value.title} ${value.last_message || ""}`.toLocaleLowerCase().includes(historySearch.toLocaleLowerCase()));
  const welcome = !threadId && !send.isPending;
  return <section aria-label={t("agent.chat.brand")} className={`agent-chat-page${sidebar ? " history-open" : ""}${welcome ? " is-welcome" : ""}`}>
    {sidebar && <button tabIndex={-1} className="agent-sidebar-scrim" aria-label={t("agent.history.closeScrim")} onClick={closeSidebar} />}
    <aside id="agent-history" ref={sidebarPanel} className="agent-sidebar"
      role={sidebar ? "dialog" : undefined} aria-modal={sidebar || undefined} aria-label={t("agent.history.label")}>
      <header><span><img className="agent-mascot-chip" src="/static/ai-mascot.png" alt="" />{t("agent.chat.brandTitle")}</span><button className="agent-sidebar-close" aria-label={t("agent.history.closeSidebar")} onClick={closeSidebar}><PanelLeftClose size={18} /></button></header>
      <button className="agent-new-chat" disabled={send.isPending} onClick={() => selectThread("")}><MessageSquarePlus size={18} />{t("agent.history.newChat")}</button>
      <button type="button" className="agent-new-chat agent-memory-trigger" onClick={() => { setSidebar(false); setMemoryOpen(true); }}><Brain size={17} />{t("agent.memory.label")}</button>
      <div className="agent-history-search">
        <Search size={16} aria-hidden="true" />
        <input ref={historyInput} type="search" aria-label={t("agent.history.searchLabel")} placeholder={t("agent.history.searchPlaceholder")} value={historySearch} onChange={event => setHistorySearch(event.target.value)} />
        {historySearch && <button type="button" aria-label={t("agent.history.clearSearch")} onClick={() => {
          setHistorySearch("");
          historyInput.current?.focus();
        }}><X size={15} /></button>}
      </div>
      <div className="agent-history-list">
        <small>{t("agent.history.recent")}</small>
        {threads.isLoading && <Skeleton lines={3} />}
        {threads.error && <button onClick={() => threads.refetch()}>{t("agent.history.loadFailed")}</button>}
        {!threads.isLoading && !threads.error && history.length === 0 && <p>{historySearch ? t("agent.history.noMatch") : t("agent.history.emptyStart")}</p>}
        {history.map(value => <button key={value.id} aria-current={value.id === threadId ? "page" : undefined} disabled={send.isPending} onClick={() => selectThread(value.id)} title={value.title}><span>{value.title || t("agent.history.untitled")}</span><small>{recentRuns.data?.runs.some(r => r.thread_id === value.id && agentRunActive(r)) ? t("agent.history.inProgress") : formatAgentThreadTime(value.updated_at)}</small></button>)}
      </div>
    </aside>
    <div className="agent-chat-main" inert={sidebar}>
      <header className="agent-chat-header">
        <button ref={historyButton} className="agent-history-button" aria-label={t("agent.history.open")} aria-expanded={sidebar}
          aria-controls="agent-history" onClick={() => setSidebar(true)}><History size={20} /></button>
        <div className="agent-heading">
          <img className="agent-mascot-title" src="/static/ai-mascot.png" alt="" />
          <div><strong>{thread.data?.thread.title || t("agent.chat.brand")}</strong><AgentBalance owner={user.id} /></div>
        </div>
        <button type="button" className="agent-header-action" aria-label={t("agent.memory.label")} title={t("agent.memory.title")} onClick={() => setMemoryOpen(true)}><Brain size={19} /></button>
        <button type="button" className="agent-header-action" aria-label={t("agent.history.newChat")} disabled={send.isPending} onClick={() => selectThread("")}><MessageSquarePlus size={19} /></button>
      </header>
      <div className="agent-transcript" ref={transcript} onScroll={() => { const el = transcript.current; if (el) setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < 90); }}>
        {welcome && <div className="agent-welcome">
          <img className="agent-welcome-mascot" src="/static/ai-mascot.png" alt="" />
          <h1>{t("agent.welcome.title")}</h1>
          <div className="agent-starter-grid">
            {suggestions.map(({ titleKey, promptKey, icon: Icon }) => (
              <button key={titleKey} title={t(promptKey)} onClick={() => {
                setDrafts(current => ({ ...current, [threadId]: t(promptKey) }));
                composer.current?.focus();
              }}>
                <span className="agent-starter-icon"><Icon size={17} /></span>
                <span>{t(titleKey)}</span>
                <ArrowUpRight className="agent-starter-arrow" size={16} />
              </button>
            ))}
          </div>
        </div>}
        {threadId && thread.isLoading && <Skeleton lines={4} />}
        <div className="agent-message-list" aria-label={t("agent.chat.messagesLabel")}>
          {messages.filter(message => !message.payload?.followup && !message.payload?.hidden).map(message => {
            // 主题设计回复：识别配色（JSON/表格/列表/CSS）→ 色板预览 + 细粒度元素标签 + 一键应用。
            const chatTheme = message.role === "assistant" ? parseThemeFromChat(message.content) : null;
            const isActiveCustom = chatTheme != null && themeSnapshot.isCustom
              && themeSnapshot.spec.primary === chatTheme.spec.primary
              && (themeSnapshot.spec.bg || "") === (chatTheme.spec.bg || "")
              && (themeSnapshot.spec.surface || "") === (chatTheme.spec.surface || "")
              && (themeSnapshot.spec.mode || "") === (chatTheme.spec.mode || "")
              && (themeSnapshot.spec.cardRadius ?? -1) === (chatTheme.spec.cardRadius ?? -1)
              && (themeSnapshot.spec.tvFocusColor || "") === (chatTheme.spec.tvFocusColor || "");
            const themeApplied = chatTheme != null && (appliedThemeIds.includes(message.id) || isActiveCustom);
            const themeTags = chatTheme ? [
              chatTheme.spec.mode === "dark" ? t("agent.theme.modeDark") : chatTheme.spec.mode === "light" ? t("agent.theme.modeLight") : null,
              chatTheme.spec.cardRadius !== undefined ? t("agent.theme.cardRadius", { radius: chatTheme.spec.cardRadius }) : null,
              chatTheme.spec.glass === true ? t("agent.theme.glass") : chatTheme.spec.glass === false ? t("agent.theme.solid") : null,
              chatTheme.spec.tvFocusColor ? t("agent.theme.tvFocus") : null,
              chatTheme.fontScale ? t("agent.theme.fontScale", { scale: Math.round(chatTheme.fontScale * 100) }) : null,
            ].filter((item): item is string => Boolean(item)) : [];
            const copyableResources = message.role === "assistant" ? extractCopyableResources(message.content) : [];
            const displayContent = chatTheme ? stripThemeContractForDisplay(message.content, chatTheme) : message.content;
            const themePreviewStyle = chatTheme ? ({
              "--preview-bg": chatTheme.spec.bg || (chatTheme.spec.mode === "dark" ? "#12151c" : "#fafbfc"),
              "--preview-surface": chatTheme.spec.surface || (chatTheme.spec.mode === "dark" ? "#1b202b" : "#ffffff"),
              "--preview-nav-bg": chatTheme.spec.navBg || chatTheme.spec.surface || (chatTheme.spec.mode === "dark" ? "#181d27" : "#ffffff"),
              "--preview-primary": chatTheme.spec.buttonBg || chatTheme.spec.primary,
              "--preview-on-primary": chatTheme.spec.buttonText || chatTheme.spec.onPrimary,
              "--preview-ink": chatTheme.spec.ink || (chatTheme.spec.mode === "dark" ? "#eef2f6" : "#18191c"),
              "--preview-muted": chatTheme.spec.muted || (chatTheme.spec.mode === "dark" ? "#9aa4b2" : "#5f6874"),
              "--preview-border": chatTheme.spec.border || (chatTheme.spec.mode === "dark" ? "rgba(255,255,255,.14)" : "rgba(24,25,28,.12)"),
              "--preview-radius": `${chatTheme.spec.cardRadius ?? 14}px`,
              "--preview-btn-radius": `${Math.min(chatTheme.spec.buttonRadius ?? 12, 999)}px`,
            } as CSSProperties) : undefined;
            const hasStages = message.role === "assistant" && (message.payload?.stages || []).length > 0;
            const hasLog = message.role === "assistant" && (message.payload?.log || []).some(line => line.kind !== "think");
            return <article className={`chat-turn ${message.role}`} key={message.id}>{message.role === "assistant" ? <img className="chat-avatar assistant" src="/static/ai-mascot.png" alt="" /> : <div className="chat-avatar">{t("agent.chat.youAvatar")}</div>}<div className="chat-turn-content"><span className="chat-author">{message.role === "assistant" ? t("agent.chat.brand") : user.username}</span>{(message.payload?.images || []).length > 0 && <div className="chat-images">{(message.payload?.images || []).map(id => {
              const imgUrl = endpoints.agentImageUrl(id);
              const imgKey = `${message.id}:img:${id}`;
              const imgCopied = copiedKey === imgKey;
              return <span key={id} className="chat-image-wrap"><img src={imgUrl} alt={t("agent.chat.imageAlt")} loading="lazy" /><button type="button" className={`chat-image-copy${imgCopied ? " copied" : ""}`} aria-label={t("agent.chat.copyImage")} onClick={async () => {
                const res = await copyImageFromSrc(imgUrl);
                if (res.ok) {
                  setCopiedKey(imgKey);
                  window.setTimeout(() => setCopiedKey(cur => (cur === imgKey ? "" : cur)), 1800);
                } else {
                  setNotice(res.reason || tNow("agent.notice.imageCopyFailed"));
                }
              }}>{imgCopied ? <Check size={11} /> : <Copy size={11} />}{imgCopied ? t("agent.chat.copied") : t("agent.chat.copy")}</button></span>;
            })}</div>}<AgentMarkdown content={displayContent} role={message.role} />{copyableResources.length > 0 && <div className="chat-resource-copy-bar" aria-label={t("agent.chat.resourcesBarLabel")}>
              {copyableResources.map((res, idx) => {
                const key = `${message.id}:res:${idx}`;
                const isCopied = copiedKey === key;
                return <button
                  key={key}
                  type="button"
                  className={`chat-resource-copy-btn${isCopied ? " copied" : ""}`}
                  title={res.detail ? `${res.detail}\n${res.value}` : res.value}
                  onClick={async () => {
                    const result = await copyText(res.value);
                    if (result.ok) {
                      setCopiedKey(key);
                      window.setTimeout(() => setCopiedKey(cur => (cur === key ? "" : cur)), 1800);
                    } else {
                      setNotice(tNow("agent.notice.copyLinkFailed"));
                    }
                  }}
                >
                  {isCopied ? <Check size={13} /> : <Copy size={13} />}
                  <span>{isCopied ? t("agent.chat.copied") : res.label}</span>
                  {res.detail && <small>{res.detail}</small>}
                </button>;
              })}
            </div>}{chatTheme && <div className="chat-theme-apply" style={themePreviewStyle}>
              <div className="chat-theme-preview-mock" aria-hidden="true">
                <div className="chat-theme-preview-nav">
                  <span className="chat-theme-preview-brand"><i />{chatTheme.spec.name}</span>
                  <span className="chat-theme-preview-pill">{t("agent.theme.previewSelected")}</span>
                </div>
              </div>
              <div className="chat-theme-apply-row">
                <span className="chat-theme-swatches">{[chatTheme.spec.bg, chatTheme.spec.surface, chatTheme.spec.primary, chatTheme.spec.navBg, chatTheme.spec.tvFocusColor, chatTheme.spec.info].filter((c): c is string => Boolean(c)).slice(0, 6).map((swatch, index) => <i key={index} className="chat-theme-swatch" style={{ background: swatch }} />)}</span>
                <span className="chat-theme-meta">{chatTheme.spec.name}{chatTheme.font ? t("agent.theme.fontLabel", { font: chatTheme.font }) : ""}</span>
                {themeTags.length > 0 && <span className="chat-theme-tags">{themeTags.map(tag => <small key={tag} className="chat-theme-tag">{tag}</small>)}</span>}
                {themeApplied ? <b className="chat-theme-done">{t("agent.theme.applied")}</b> : <span className="chat-theme-action"><GlassButton onClick={() => {
                  themeStore.applyCustom(chatTheme.spec);
                  const prefPatch = {
                    ...(chatTheme.font ? { ui_font: chatTheme.font } : {}),
                    ...(chatTheme.fontScale ? { ui_font_scale: chatTheme.fontScale } : {}),
                  };
                  if (Object.keys(prefPatch).length > 0) onPreferences(prefPatch);
                  setAppliedThemeIds(current => [...current, message.id]);
                }}>{t("agent.theme.apply")}</GlassButton></span>}
              </div>
            </div>}{message.role === "assistant" && <>
            <AgentUiArtifactList documents={message.payload?.ui} runId={message.payload?.run_id || ""} handlers={uiHandlers} />
            <AgentApprovals approvals={message.payload?.approvals || []} runId={message.payload?.run_id || ""} confirmPending={confirm.isPending} confirmedActions={confirmed} onConfirm={(runId, proposalId) => confirm.mutate({ runId, proposalId })} />
            <AgentJobProgress jobs={message.payload?.jobs} tasks={jobsQuery.data?.jobs || []} />
            {message.payload?.model_warning && <p className="agent-message-warning">{message.payload.model_warning}</p>}
            <div className="agent-meta-bar">
              <button className="agent-copy" aria-label={t("agent.chat.copyAnswer")} onClick={async () => { const result = await copyText(message.content); setCopied(result.ok ? message.id : ""); if (!result.ok) setNotice(tNow("agent.notice.copyTextFailed")); }}>{copied === message.id ? <Check size={13} /> : <Copy size={13} />}{copied === message.id ? t("agent.chat.copied") : t("agent.chat.copy")}</button>
              {hasStages && <details className="agent-process agent-process-pill agent-stage-block"><summary>{t("agent.chat.stagesSummary")} · {message.payload?.stages?.length}</summary><ol className="agent-stage-timeline">{(message.payload?.stages || []).map((stage, index) => <li key={index}><Check size={12} /><span>{stage.text}</span></li>)}</ol></details>}
              {hasLog && <details className="agent-process agent-process-pill"><summary>{t("agent.chat.processSummary")}</summary><AgentActivity log={message.payload?.log} /></details>}
              {message.payload?.model_used && <small className="agent-model-tag" title={t("agent.chat.modelTooltip")}>{message.payload.model_used}{message.payload.model_mode ? ` · ${message.payload.model_mode}` : ""}</small>}
              {message.payload?.usage && message.payload.usage.total_tokens > 0 && <small className="agent-usage-tag" title={formatAgentUsageTooltip(message.payload.usage)}>{formatAgentTokenUsage(message.payload.usage)}</small>}
            </div>
          </>}</div></article>; })}
          {send.isPending && <article className="chat-turn user"><div className="chat-avatar">{t("agent.chat.youAvatar")}</div><div className="chat-turn-content"><span className="chat-author">{user.username}</span>{pendingImages.length > 0 && <div className="chat-images">{pendingImages.map((data, index) => <img key={index} src={data} alt={t("agent.chat.imageAlt")} />)}</div>}<AgentMarkdown content={send.variables.content} /></div></article>}
          {busy && <article className="chat-turn assistant"><img className="chat-avatar assistant" src="/static/ai-mascot.png" alt="" /><div className="chat-turn-content"><span className="chat-author">{t("agent.chat.brand")}</span><div className="agent-working" role="status"><LoaderCircle size={15} className="spin" /><span>{send.isPending ? t("agent.working.submitting") : run?.status === "composing" ? t("agent.working.composing") : lastLive ? lastLive.text : t("agent.working.researching")}</span>{!send.isPending && run?.result?.usage && run.result.usage.total_tokens > 0 && <small className="agent-working-usage" title={formatAgentUsageTooltip(run.result.usage)}>Token {run.result.usage.total_tokens.toLocaleString("en-US")}</small>}{elapsedLabel && <small className="agent-working-elapsed">{elapsedLabel}</small>}</div>{liveStages.length > 0 && <ol className="agent-live-stages" aria-label={t("agent.chat.stagesLabel")}>{liveStages.map((line, index) => <li key={index} className={`${line.kind === "steering" ? "is-steering" : ""}${index === liveStages.length - 1 ? " is-latest" : ""}`}><Check size={12} /><span>{line.text}</span></li>)}</ol>}{!send.isPending && run?.result?.stream_answer && !(liveStages.length > 0 && liveStages[liveStages.length - 1].text.includes(run.result.stream_answer.trim())) && <div className="agent-stream"><AgentMarkdown content={run.result.stream_answer} role="assistant" /><span className="agent-stream-cursor" aria-hidden="true" /></div>}{!send.isPending && ((run?.result?.ui || []).length > 0 || run?.result?.ui_stream?.arguments) && <AgentUiArtifactList documents={run?.result?.ui} stream={run?.result?.ui_stream} runId={run?.id} handlers={uiHandlers} />}{liveLog.length > 0 && <div className="agent-meta-bar"><details className="agent-process agent-process-pill"><summary>{t("agent.chat.logSummary")} · {liveLog.length}</summary><AgentActivity log={run?.result?.log} running={!send.isPending} /></details></div>}</div></article>}
          {run?.status === "failed" && <p className="agent-chat-error" role="alert">{run.error || t("agent.error.runFailed")}<button onClick={() => { setDrafts(current => ({...current,[threadId]:run.query})); composer.current?.focus(); }}>{t("agent.chat.reEdit")}</button></p>}
          {run?.status === "canceled" && <p className="agent-chat-note">{t("agent.chat.stoppedNote")}</p>}
        </div>
      </div>
      <div className="agent-composer-wrap">
        {!atBottom && threadId && <button type="button" className="agent-jump-latest" onClick={() => setAtBottom(true)}><ArrowDown size={16} />{t("agent.chat.jumpLatest")}</button>}
        {error && <div className="agent-chat-error" role="alert">{error.message}{(thread.error || runQuery.error) && <button onClick={() => { void thread.refetch(); if (seedRun) void runQuery.refetch(); }}>{t("agent.chat.retry")}</button>}</div>}
        {imageError && <div className="agent-chat-error" role="alert">{imageError}<button aria-label={t("agent.chat.dismissNotice")} onClick={() => setImageError("")}><X size={14} /></button></div>}
        {notice && <div className="agent-chat-note" role="status">{notice}<button aria-label={t("agent.chat.dismissNotice")} onClick={() => setNotice("")}><X size={14} /></button></div>}
        {activeElsewhere && <button className="agent-other-run" disabled={send.isPending} onClick={() => selectThread(activeElsewhere.thread_id)}>{t("agent.chat.otherRunActive")}</button>}
        <form
          className={`agent-composer${draggingImages ? " is-dragging" : ""}`}
          onSubmit={event => { event.preventDefault(); submit(); }}
          onPaste={event => { handleImageTransfer(event.clipboardData, () => event.preventDefault()); }}
          onDragOver={event => {
            if (Array.from(event.dataTransfer?.types || []).includes("Files")) {
              event.preventDefault();
              setDraggingImages(true);
            }
          }}
          onDragLeave={() => setDraggingImages(false)}
          onDrop={event => {
            setDraggingImages(false);
            handleImageTransfer(event.dataTransfer, () => event.preventDefault());
          }}
        >
          {visionOk && pendingImages.length > 0 && <div className="agent-image-previews">{pendingImages.map((data, index) => <span key={index} className="agent-image-chip"><img src={data} alt={t("agent.chat.imageAltN", { index: index + 1 })} /><button type="button" aria-label={t("agent.chat.removeImageN", { index: index + 1 })} onClick={() => setPendingImages(current => current.filter((_, i) => i !== index))}><X size={12} /></button></span>)}</div>}
          <div className="agent-composer-row">
            {visionOk && !agentRunActive(run) && <label className="agent-image-attach" title={t("agent.chat.attachTitle")}><input type="file" accept="image/*" multiple aria-label={t("agent.chat.attachLabel")} onChange={event => { void addImages(event.target.files); event.target.value = ""; }} /><ImagePlus size={16} /></label>}
            <textarea ref={composer} disabled={send.isPending || interject.isPending} rows={1} aria-label={t("agent.chat.sendAria")} placeholder={agentRunActive(run) ? t("agent.chat.placeholderInterject") : visionOk ? t("agent.chat.placeholderVision") : t("agent.chat.placeholderDefault")} value={draft} onChange={event => setDrafts(current => ({ ...current, [threadId]: event.target.value }))} onKeyDown={event => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) { event.preventDefault(); submit(); } }} />
            {draft.length > 3600 && <span className="agent-composer-count">{Array.from(draft.trim()).length}/4000</span>}
            {agentRunActive(run) ? <div className="agent-composer-actions">{draft.trim() && <button type="submit" className="agent-send steer" aria-label={t("agent.chat.interject")} disabled={interject.isPending} title={t("agent.chat.interject")}>{interject.isPending ? <LoaderCircle size={15} className="spin" /> : <ArrowUp size={16} />}</button>}<button type="button" className="agent-send stop" aria-label={t("agent.chat.stop")} disabled={cancel.isPending} onClick={() => cancel.mutate(run!.id)}><Square size={14} fill="currentColor" /></button></div> : <button type="submit" className="agent-send" aria-label={t("agent.chat.send")} disabled={(!draft.trim() && pendingImages.length === 0) || send.isPending}>{send.isPending ? <LoaderCircle size={16} className="spin" /> : <ArrowUp size={17} />}</button>}
          </div>
        </form>
        <small className="agent-composer-help"><span>{agentRunActive(run) ? t("agent.chat.helpInterject") : visionOk ? t("agent.chat.helpVision") : t("agent.chat.helpDefault")}</span><span>{t("agent.chat.helpConfirm")}</span></small>
      </div>
    </div>
    <AgentMemoryModal owner={user.id} open={memoryOpen} onClose={() => setMemoryOpen(false)} />
  </section>;
}
