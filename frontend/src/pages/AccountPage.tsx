import { AgentBudgetEditor } from "../components/AgentBudget";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Bell, Bot, Captions, Check, ChevronDown, Cloud, Copy, Database, Download, Eye, FolderUp, GripVertical, HardDrive, LogOut, Mail, MessageSquareText, Plus, Save, SearchCheck, Server, Sparkles, TestTube2, Trash2, Type, UserPlus, Wrench, X, ScanText } from "lucide-react";
import type { InviteRecord, PermissionTreeNode, Preferences, User } from "../types";
import { api, endpoints } from "../lib/api";
import "./AccountPage.css";
import PikPakSettingsCard from "../components/PikPakSettingsCard";
import AcousticSettingsCard from "../components/AcousticSettingsCard";
import { SongDisplayPersonalCard } from "../components/SongDisplayPersonalCard";
import { SubtitleStylePersonalCard } from "../components/SubtitleStyleEditor";
import { QB_QUEUE_POLICY_QUERY_KEY } from "../lib/qbQueuePolicy";
import { GlassButton, Modal, ProgressBar, Skeleton } from "../components/Ui";
import { SettingsBetaBadge, SettingsField, SettingsSecretField, SettingsSecretInput, SettingsSegmented, SettingsSelect, SettingsToggle } from "../components/SettingsControls";
import { SettingsHint } from "../components/SettingsHint";
import { settingsGroups, SettingsArea, SettingsPanels, SettingsPanelTabs, SettingsShortcuts, SettingsSidebar, useIndependentPane } from "../components/SettingsNavigation";
import { SettingsSearchBox } from "../components/SettingsSearch";
import type { SettingsSearchEntry, SettingsTabKey } from "../lib/settingsSearch";
import { pollQuarkTvSession, startQuarkTvPolling } from "../lib/quarkTvLogin";
import { QrLoginProfileCard } from "../components/QrLogin";
import MediaSettingsSection from "../components/MediaSettingsSection";
import McpSettingsPanel from "../components/McpSettingsPanel";
import ServerPortCard from "../components/ServerPortCard";
import BackupVaultCard from "../components/BackupVaultCard";
import BuiltinProxyCard from "../components/BuiltinProxyCard";
import ProxyCoreCard from "../components/ProxyCoreCard";
import QbQueuePolicyCard from "../components/QbQueuePolicyCard";
import HardwareSettingsCard from "../components/HardwareSettingsCard";
import { useNavigate, useSearchParams } from "react-router-dom";
import { THEME_PALETTES, themeStore } from "../lib/theme";
import { UI_LOCALES, i18nStore, isUiLocale, localeNativeName, subscribeLocale, tNow, useLocale, useT, type MessageKey } from "../i18n";
import { UI_FONTS, customFontOption, ensureUiFontFace, ensureUiFontPreviewFace, uiFontPreviewStack, type UiFontOption } from "../lib/uiFonts";

type Tab = SettingsTabKey;
type SettingsSection = "ai" | "subtitles" | "aisubs" | "hardsub" | "danmaku" | "metadata" | "services";
const LEGACY_TAB_ALIASES: Record<string, Tab> = { aisubs: "subtitles", fonts: "subtitles" };
const SUBTITLE_EXTRA_SECTIONS: SettingsSection[] = ["aisubs", "hardsub"];
interface ManagedUser { id: string; username: string; role: string; enabled?: boolean; permissions?: string[]; daily_traffic_limit_gb?: number; daily_traffic_used_bytes?: number }
interface FontEntry { id?: string; name?: string; family?: string; source?: string }
interface PermissionGroup { id: string; label: string; permissions: Array<{ id: string; label: string; description?: string }> }

const SETTINGS_FIELDS: Record<SettingsSection, string[]> = {
  ai: ["providers", "enabled", "episode_mapping_enabled", "scrape_frame_identify", "agent_file_approval_mode", "agent_download_delete_approval_mode", "base_url", "model", "api_key", "clear_api_key", "fallback_enabled", "fallback_base_url", "fallback_model", "fallback_api_key", "clear_fallback_api_key", "follow_group_prompt", "follow_translate_prompt", "quick_auto_default", "default_requirements", "resource_sites"],
  subtitles: ["opensubtitles_enabled", "opensubtitles_base_url", "opensubtitles_api_key", "clear_opensubtitles_api_key"],
  aisubs: ["enabled", "provider", "base_url", "model", "api_key", "clear_aisubs_api_key", "providers", "language", "segment_seconds", "overlap_seconds", "per_user_active_limit", "max_concurrent", "request_timeout", "max_retries", "translate_batch_size", "font_family", "fonts"],
  hardsub: ["enabled", "scan_stride", "use_gpu", "detect_language", "text_score", "min_box_height", "font_family", "fonts"],
  danmaku: ["enabled", "app_id", "app_secret_1", "app_secret_2", "clear_app_secret_1", "clear_app_secret_2", "version", "user_token", "clear_user_token"],
  metadata: ["tmdb_enabled", "tmdb_bearer_token", "clear_tmdb_bearer_token"],
  services: ["qb_url", "qb_username", "qb_password", "post_seed_transcode_enabled", "post_seed_transcode_ratio", "auto_backfill_enabled", "email_smtp_host", "email_smtp_port", "email_smtp_username", "email_smtp_password", "email_smtp_security", "email_from_name", "quark_enabled", "quark_openlist_base", "quark_openlist_admin_username", "quark_openlist_admin_password", "pikpak_enabled", "pikpak_rolling_enabled", "pikpak_stalled_hours", "pikpak_daily_traffic_gb"],
};

// AI 字幕语音识别服务: 各平台的默认 Base URL 与推荐模型 ID
// (切换平台时, 为空或仍是另一家默认值的字段自动联动; 与后端
// rules/asr_providers.py 注册表同构)。
const AISUBS_PROVIDER_DEFAULTS: Record<string, string> = {
  openrouter: "https://openrouter.ai/api/v1",
  elevenlabs: "https://api.elevenlabs.io/v1",
  deepgram: "https://api.deepgram.com/v1",
  speechmatics: "https://eu1.asr.api.speechmatics.com/v2",
  assemblyai: "https://api.assemblyai.com/v2",
  groq: "https://api.groq.com/openai/v1",
  vercel: "https://ai-gateway.vercel.sh/v4/ai",
};
const AISUBS_PROVIDER_MODELS: Record<string, string> = {
  openrouter: "microsoft/mai-transcribe-2",
  elevenlabs: "scribe_v3",
  deepgram: "nova-3",
  speechmatics: "enhanced",
  assemblyai: "assemblyai-stt-3-7",
  groq: "whisper-large-v3",
  vercel: "microsoft/mai-transcribe-2.5",
};
const AISUBS_PROVIDER_LABELS: Record<string, MessageKey> = {
  openrouter: "acct.sub.providerOpenrouter",
  elevenlabs: "acct.sub.providerElevenlabs",
  deepgram: "acct.sub.providerDeepgram",
  speechmatics: "acct.sub.providerSpeechmatics",
  assemblyai: "acct.sub.providerAssemblyai",
  groq: "acct.sub.providerGroq",
  vercel: "acct.sub.providerVercel",
};
const AISUBS_MODEL_LIMIT = 6;

export function compactSettings(section: SettingsSection, value: Record<string, any>): Record<string, unknown> {
  return Object.fromEntries(SETTINGS_FIELDS[section].filter((key) => Object.prototype.hasOwnProperty.call(value, key)).map((key) => [key, value[key]]));
}

export { pikpakOffloadStatusLabel } from "../lib/pikpakStatus";

export
function EmailBindingCard() {
  const t = useT();
  const queryClient = useQueryClient();
  const bound = useQuery({ queryKey: ["account-email"], queryFn: endpoints.accountEmail });
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [countdown, setCountdown] = useState(0);
  const [note, setNote] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  useEffect(() => {
    if (countdown <= 0) return undefined;
    const timer = window.setTimeout(() => setCountdown((value) => value - 1), 1000);
    return () => window.clearTimeout(timer);
  }, [countdown]);
  const errorMessage = (error: unknown) => (error instanceof Error ? error.message : String(error));
  const sendCode = useMutation({
    mutationFn: () => endpoints.sendAccountEmailCode(email.trim()),
    onSuccess: (data) => { setCountdown(data.cooldown || 40); setNote({ kind: "ok", text: tNow("acct.email.codeSent") }); },
    onError: (error) => {
      const text = errorMessage(error);
      // 429 冷却中: 解析等待秒数并启动按钮倒计时(否则按钮回到可点态但服务端仍拒)。
      const wait = / traveled (\d+) 秒|请 (\d+) 秒后再试/.exec(text);
      const seconds = wait ? Number(wait[1] || wait[2]) : 0;
      if (seconds > 0) setCountdown(seconds);
      setNote({ kind: "err", text });
    },
  });
  const verify = useMutation({
    mutationFn: () => endpoints.verifyAccountEmail(email.trim(), code.trim()),
    onSuccess: () => {
      setNote({ kind: "ok", text: tNow("acct.email.bindSuccess") });
      setCode(""); setEmail("");
      queryClient.invalidateQueries({ queryKey: ["account-email"] });
      queryClient.invalidateQueries({ queryKey: ["auth"] });
    },
    onError: (error) => setNote({ kind: "err", text: errorMessage(error) }),
  });
  const unbind = useMutation({
    mutationFn: endpoints.unbindAccountEmail,
    onSuccess: () => {
      setNote({ kind: "ok", text: tNow("acct.email.unbindSuccess") });
      setEmail(""); setCode("");
      queryClient.invalidateQueries({ queryKey: ["account-email"] });
      queryClient.invalidateQueries({ queryKey: ["auth"] });
    },
    onError: (error) => setNote({ kind: "err", text: errorMessage(error) }),
  });
  const setPush = useMutation({
    mutationFn: (enabled: boolean) => endpoints.setAccountEmailPush(enabled),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["account-email"] }),
    onError: (error) => setNote({ kind: "err", text: errorMessage(error) }),
  });
  const current = bound.data?.email || "";
  const pushEnabled = bound.data?.push_enabled === true;
  const busy = sendCode.isPending || verify.isPending || unbind.isPending || setPush.isPending;
  return (
    <div className="email-binding-card">
      <div className="preference-heading"><div><h3><Mail size={18} aria-hidden="true" />{t("acct.email.title")}<SettingsHint label={t("acct.email.title")}>{t("acct.email.subtitle")}</SettingsHint></h3></div></div>
      {current ? (
        <p className="success-note" role="status">{t("acct.email.boundWith", { email: current })}</p>
      ) : (
        <>
          <div className="email-code-row">
            <SettingsField label={t("acct.email.addressLabel")} hint={t("set.help.emailAddress")}>
              <input value={email} placeholder="you@example.com" autoComplete="email" onChange={(event) => setEmail(event.target.value)} />
            </SettingsField>
            <GlassButton disabled={busy || countdown > 0 || !email.trim()} onClick={() => sendCode.mutate()}>
              {sendCode.isPending ? t("acct.email.sending") : countdown > 0 ? t("acct.email.resendIn", { seconds: countdown }) : t("acct.email.getCode")}
            </GlassButton>
          </div>
          <SettingsField label={t("acct.email.codeLabel")} hint={t("set.help.code")}>
            <input value={code} placeholder={t("acct.email.codePlaceholder")} inputMode="numeric" maxLength={6} onChange={(event) => setCode(event.target.value.replace(/\D/g, ""))} />
          </SettingsField>
          <GlassButton className="primary" disabled={busy || !email.trim() || code.trim().length !== 6} onClick={() => verify.mutate()}>
            {verify.isPending ? t("acct.common.binding") : t("acct.email.confirmBind")}
          </GlassButton>
        </>
      )}
      {current && <div className="email-push-row"><SettingsToggle label={t("acct.email.pushToggleLabel")} hint={t("set.help.mail")} checked={pushEnabled} onChange={(checked) => setPush.mutate(checked)} /></div>}
      {current && <GlassButton disabled={busy} onClick={() => unbind.mutate()}>{unbind.isPending ? t("acct.common.unbinding") : t("acct.email.unbind")}</GlassButton>}
      {bound.error && <div className="form-error">{errorMessage(bound.error)}</div>}
      {note && <div className={note.kind === "ok" ? "success-note" : "form-error"} role="status">{note.text}</div>}
    </div>
  );
}

function QuarkLoginCard({ tokenSet = false }: { tokenSet?: boolean }) {
  const t = useT();
  const queryClient = useQueryClient();
  const [session, setSession] = useState<{ qr_data: string; session_id: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [polling, setPolling] = useState(false);
  const [note, setNote] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const generation = useRef(0);

  useEffect(() => () => { generation.current += 1; }, []);
  useEffect(() => {
    if (!session || !polling) return;
    return startQuarkTvPolling(
      () => pollQuarkTvSession(session.session_id),
      (result) => {
        if (result.status === "pending") return;
        setPolling(false);
        setSession(null);
        if (result.status === "superseded") {
          setNote({ kind: "err", text: tNow("acct.quark.qrSuperseded") });
          return;
        }
        setNote({ kind: result.ok ? "ok" : "err", text: result.message || tNow("acct.quark.statusUpdated") });
        if (result.ok) void queryClient.invalidateQueries({ queryKey: ["settings"] });
      },
      (error) => {
        setPolling(false);
        // OpenList 未配置时 TV 令牌其实已保存成功：这是成功+待补配，不是失败。
        const text = error instanceof Error ? error.message : String(error);
        if (text.includes("令牌已保存")) {
          setNote({ kind: "ok", text: tNow("acct.quark.tvLoginSavedWithNote", { text }) });
          void queryClient.invalidateQueries({ queryKey: ["settings"] });
          return;
        }
        setNote({ kind: "err", text: error instanceof Error ? error.message : tNow("acct.quark.loginFailedRetry") });
      },
    );
  }, [queryClient, session, polling]);

  const generate = async () => {
    const id = ++generation.current;
    setBusy(true); setNote(null); setPolling(false); setSession(null);
    try {
      const result = await api<{ qr_data: string; session_id: string }>("/api/v1/quark/login/tv/qr", { method: "POST", body: "{}" });
      if (generation.current !== id) return;
      setSession(result); setPolling(true);
      setNote({ kind: "ok", text: tNow("acct.quark.waitingAuth") });
    } catch (error) {
      if (generation.current === id) setNote({ kind: "err", text: error instanceof Error ? error.message : tNow("acct.quark.qrGenerateFailed") });
    } finally {
      if (generation.current === id) setBusy(false);
    }
  };

  return (
    <div className="settings-subcard quark-login-card">
      <p className="settings-subcard-title"><strong>{t("acct.quark.title")}</strong><SettingsHint label={t("acct.quark.title")}>{t("acct.quark.tvChannelHelp")}</SettingsHint></p>
      <GlassButton onClick={() => { void generate(); }} disabled={busy}>
        {busy ? t("acct.quark.generating") : session ? t("acct.quark.regenerate") : tokenSet ? t("acct.quark.rescanRefresh") : t("acct.quark.generate")}
      </GlassButton>
      {session && !polling && <GlassButton onClick={() => { setNote(null); setPolling(true); }}>{t("acct.quark.retryLink")}</GlassButton>}
      {!session && (tokenSet
        ? <div role="status" className="success-note" style={{ margin: "8px 0 0" }}>{t("acct.quark.loggedInHint")}</div>
        : <p className="settings-help" style={{ margin: "8px 0 0" }}>{t("acct.quark.notLoggedInHint")}</p>)}
      {session && (
        <div style={{ margin: "10px 0", textAlign: "center" }}>
          <img src={`data:image/png;base64,${session.qr_data}`} alt={t("acct.quark.qrAlt")} width={230} height={230} style={{ maxWidth: "100%", height: "auto" }} />
          <p className="settings-help">{t("acct.quark.scanHint")}</p>
        </div>
      )}
      {note && <div role="status" className={note.kind === "ok" ? "success-note" : "error-note"} style={{ marginTop: 8 }}>{note.text}</div>}
    </div>
  );
}

export default function AccountPage({ user, preferences, onPreferences, onLogout }: {
  user: User;
  preferences?: Preferences;
  onPreferences?: (patch: Partial<Preferences>) => void;
  onLogout: () => void;
}) {
  const t = useT();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const requestedTabParam = searchParams.get("tab");
  const requestedTab = requestedTabParam ? LEGACY_TAB_ALIASES[requestedTabParam] ?? requestedTabParam : null;
  const [tab, setTab] = useState<Tab>("profile");
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [queueDirty, setQueueDirty] = useState(false);
  const [savingLeave, setSavingLeave] = useState(false);
  const [paneAnchor, setPaneAnchor] = useState<string>();
  const [pendingAnchor, setPendingAnchor] = useState<{ id: string; label?: MessageKey }>();
  const selectPane = useCallback((anchor?: string) => {
    setPaneAnchor(anchor);
    setPendingAnchor(undefined);
  }, []);
  const settingsDirtyRef = useRef(false);
  const dirtyParts = useRef({ settings: false, proxy: false, proxyCore: false, queue: false, hardware: false });
  const proxySaveRef = useRef<null | (() => Promise<unknown>)>(null);
  const proxyCoreSaveRef = useRef<null | (() => Promise<unknown>)>(null);
  const hardwareSaveRef = useRef<null | (() => Promise<unknown>)>(null);
  const settingsSaveRef = useRef<null | (() => Promise<unknown>)>(null);
  const requestedTabRef = useRef<string | null>(null);
  const [pendingLeave, setPendingLeave] = useState<LeaveTarget | null>(null);
  const allowedSettings = user.permissions.includes("settings.manage") || user.is_admin;
  const allowedUsers = user.permissions.includes("users.manage") || user.is_admin;
  const acousticCapsQuery = useQuery({
    queryKey: ["acoustic-capabilities"],
    queryFn: endpoints.acousticCapabilities,
    staleTime: 30_000,
    retry: false,
  });
  const acousticEnabled = Boolean(acousticCapsQuery.data?.enabled);
  const songRecognizeEnabled = Boolean(acousticCapsQuery.data?.effective_song_recognize);
  const handleSettingsDirty = useCallback((dirty: boolean) => {
    dirtyParts.current.settings = dirty;
    settingsDirtyRef.current = dirty || dirtyParts.current.proxy || dirtyParts.current.proxyCore || dirtyParts.current.queue || dirtyParts.current.hardware;
    setSettingsDirty(settingsDirtyRef.current);
  }, []);
  const handleProxyDirty = useCallback((dirty: boolean) => {
    dirtyParts.current.proxy = dirty;
    settingsDirtyRef.current = dirty || dirtyParts.current.settings || dirtyParts.current.proxyCore || dirtyParts.current.queue || dirtyParts.current.hardware;
    setSettingsDirty(settingsDirtyRef.current);
  }, []);
  const handleProxyCoreDirty = useCallback((dirty: boolean) => {
    dirtyParts.current.proxyCore = dirty;
    settingsDirtyRef.current = dirty || dirtyParts.current.settings || dirtyParts.current.proxy || dirtyParts.current.queue || dirtyParts.current.hardware;
    setSettingsDirty(settingsDirtyRef.current);
  }, []);
  const handleQueueDirty = useCallback((dirty: boolean) => {
    dirtyParts.current.queue = dirty;
    setQueueDirty(dirty);
    settingsDirtyRef.current = dirty || dirtyParts.current.settings || dirtyParts.current.proxy || dirtyParts.current.proxyCore || dirtyParts.current.hardware;
    setSettingsDirty(settingsDirtyRef.current);
  }, []);
  const handleHardwareDirty = useCallback((dirty: boolean) => {
    dirtyParts.current.hardware = dirty;
    settingsDirtyRef.current = Object.values(dirtyParts.current).some(Boolean);
    setSettingsDirty(settingsDirtyRef.current);
  }, []);
  const openTab = useCallback((next: Tab, anchor?: string, label?: MessageKey) => {
    setTab(next);
    setPaneAnchor(anchor);
    setPendingAnchor(anchor ? { id: anchor, label } : undefined);
    if (!anchor && window.scrollY > 0) window.scrollTo({ top: 0 });
  }, []);
  const leaveNow = useCallback((target: LeaveTarget) => {
    setPendingLeave(null);
    settingsDirtyRef.current = false;
    dirtyParts.current = { settings: false, proxy: false, proxyCore: false, queue: false, hardware: false };
    setQueueDirty(false);
    setSettingsDirty(false);
    if (target.kind === "tab") {
      openTab(target.tab, target.anchor, target.label);
    } else {
      navigate(target.path);
    }
  }, [navigate, openTab]);
  // 有未保存修改时，切换设置 tab / 站内跳转 / 刷新关闭都要先经过确认。
  const requestTab = useCallback((next: Tab, anchor?: string, label?: MessageKey) => {
    if (next !== tab && settingsDirtyRef.current) setPendingLeave({ kind: "tab", tab: next, anchor, label });
    else openTab(next, anchor, label);
  }, [openTab, tab]);
  useEffect(() => {
    if (!pendingAnchor) return;
    let attempt = 0;
    let timer: number;
    const reveal = () => {
      const element = document.getElementById(pendingAnchor.id);
      if (!element || element.closest("[hidden]")) {
        if (++attempt < 48) timer = window.setTimeout(reveal, 100);
        return;
      }
      const label = pendingAnchor.label && tNow(pendingAnchor.label);
      const field = label && Array.from(element.querySelectorAll<HTMLElement>("[data-setting-label]"))
        .find(item => item.dataset.settingLabel === label && !item.closest("[hidden]"));
      revealSettingAnchor(field || element);
      setPendingAnchor(undefined);
    };
    timer = window.setTimeout(reveal, 60);
    return () => window.clearTimeout(timer);
  }, [pendingAnchor, tab]);
  useEffect(() => {
    // 智能追番/字幕/弹幕/元数据/服务连接五个设置页签共享同一份设置数据，
    // 服务端组装要读 AB 配置与字体目录。进页面就预热，点击 tab 直接命中
    // 缓存渲染，首个设置 tab 不必独自承担一次完整网络往返的骨架屏。
    if (!allowedSettings) return;
    void queryClient.prefetchQuery({ queryKey: ["settings"], queryFn: endpoints.settings });
    void queryClient.prefetchQuery({ queryKey: ["media-roots"], queryFn: endpoints.mediaRoots });
  }, [allowedSettings, queryClient]);
  const tabGroups = useMemo(() => settingsGroups(allowedSettings, allowedUsers), [allowedSettings, allowedUsers]);
  const tabs = useMemo(() => tabGroups.flatMap(group => group.tabs), [tabGroups]);
  useEffect(() => {
    const section = searchParams.get("section");
    const target = tabs.find(key => key === requestedTab);
    const request = target ? JSON.stringify([requestedTabParam, section]) : null;
    const previous = requestedTabRef.current;
    requestedTabRef.current = request;
    if (!target || request === previous) return;
    const anchor = requestedTabParam === "fonts" ? "subtitles-fonts"
      : requestedTabParam === "aisubs" ? "subtitles-aisubs"
      : target === "services" && section === "pikpak" ? "services-pikpak" : undefined;
    requestTab(target, anchor);
  }, [tabs, requestedTabParam, requestedTab, requestTab, searchParams]);
  // 站内跳转拦截：有未保存修改时，点击任何离开 /account 的链接先弹确认。
  useEffect(() => {
    if (!settingsDirty) return;
    const onCaptureClick = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const anchor = event.target instanceof Element ? event.target.closest("a[href]") : null;
      if (!(anchor instanceof HTMLAnchorElement)) return;
      const url = new URL(anchor.href, window.location.href);
      if (url.origin !== window.location.origin || url.pathname === "/account") return;
      event.preventDefault();
      event.stopPropagation();
      setPendingLeave({ kind: "route", path: `${url.pathname}${url.search}${url.hash}` });
    };
    document.addEventListener("click", onCaptureClick, true);
    return () => document.removeEventListener("click", onCaptureClick, true);
  }, [settingsDirty]);
  // 刷新/关闭浏览器标签页：交给浏览器原生确认。
  useEffect(() => {
    if (!settingsDirty) return;
    const handler = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [settingsDirty]);
  const confirmLeave = async (target: LeaveTarget) => {
    if (dirtyParts.current.queue) return;
    setPendingLeave(null);
    setSavingLeave(true);
    let savingAnchor: string | undefined;
    try {
      if (dirtyParts.current.settings) await settingsSaveRef.current?.();
      // Each independent card owns its error and draft. Reveal it again if
      // save-and-leave fails while the user is looking at another pane.
      const saves = [
        ["proxy", "services-proxy", proxySaveRef],
        ["proxyCore", "services-proxy-core", proxyCoreSaveRef],
        ["hardware", "services-hardware", hardwareSaveRef],
      ] as const;
      for (const [part, anchor, save] of saves) {
        if (!dirtyParts.current[part]) continue;
        savingAnchor = anchor;
        await save.current?.();
      }
      leaveNow(target);
    } catch {
      if (savingAnchor) openTab(tab, savingAnchor);
    } finally {
      setSavingLeave(false);
    }
  };
  return <section className="page account-page">
    <header className="page-heading settings-heading">
      <div className="settings-title"><h1>{t("set.nav.title")}</h1>{settingsDirty && <span className="settings-dirty-hint">{t("account.dirtyHint")}</span>}</div>
      <SettingsSearchBox isAdmin={user.is_admin} acousticEnabled={acousticEnabled} allowedTabs={tabs} onNavigate={(entry: SettingsSearchEntry) => requestTab(entry.tab, entry.anchor, entry.matchedLabel)} />
    </header>
    <div className="settings-layout">
      <SettingsSidebar groups={tabGroups} tab={tab} dirty={settingsDirty} navigate={requestTab} />
      <SettingsPanels tab={tab} anchor={paneAnchor} admin={user.is_admin} acoustic={acousticEnabled} select={selectPane}>
        <div className="settings-content" key={tab}>
        {tab === "profile" && <SettingsShortcuts tabs={tabs} navigate={requestTab} />}
        {tab === "profile" && <Profile user={user} onLogout={onLogout} />}
        {tab === "personal" && <section className="settings-section">
          <div className="settings-section-head"><h2>{t("account.personal.title")}</h2></div>
          <SettingsPanelTabs />
          <div className="settings-groups">
            <SettingsArea anchor="personal-theme"><ThemePaletteCard preferences={preferences} onPreferences={onPreferences} canManage={user.is_admin} /></SettingsArea>
            <SettingsArea anchor="personal-subtitle-style"><SubtitleStylePersonalCard preferences={preferences} onPreferences={onPreferences} /></SettingsArea>
            <SettingsArea anchor="personal-song-badge"><SongDisplayPersonalCard preferences={preferences} onPreferences={onPreferences} acousticEnabled={acousticEnabled} songRecognizeEnabled={songRecognizeEnabled} /></SettingsArea>
          </div>
        </section>}
        {tab === "ai" && <><SettingsForm section="ai" onDirtyChange={handleSettingsDirty} registerSave={(s) => { settingsSaveRef.current = s; }} />{user.is_admin && <SettingsArea anchor="ai-mcp"><McpSettingsPanel /></SettingsArea>}</>}
        {tab === "subtitles" && <SettingsForm section="subtitles" mergedSections={SUBTITLE_EXTRA_SECTIONS} onDirtyChange={handleSettingsDirty} registerSave={(s) => { settingsSaveRef.current = s; }} />}
        {tab === "danmaku" && <SettingsForm section="danmaku" onDirtyChange={handleSettingsDirty} registerSave={(s) => { settingsSaveRef.current = s; }} />}
        {tab === "metadata" && <SettingsForm section="metadata" onDirtyChange={handleSettingsDirty} registerSave={(s) => { settingsSaveRef.current = s; }} />}
        {tab === "services" && <SettingsForm section="services" onDirtyChange={handleSettingsDirty} registerSave={(s) => { settingsSaveRef.current = s; }} servicesExtras={<>
          <SettingsArea anchor="services-qbqueue"><div id="services-qbqueue" className="settings-anchor-block"><QbQueuePolicyCard onDirtyChange={handleQueueDirty} /></div></SettingsArea>
          {user.is_admin && <>
            <SettingsArea anchor="services-hardware"><div id="services-hardware" className="settings-anchor-block"><HardwareSettingsCard onDirtyChange={handleHardwareDirty} registerSave={(save) => { hardwareSaveRef.current = save; }} /></div></SettingsArea>
            <SettingsArea anchor="services-ports"><div id="services-ports" className="settings-anchor-block"><ServerPortCard /></div></SettingsArea>
            <SettingsArea anchor="services-proxy"><div id="services-proxy" className="settings-anchor-block"><BuiltinProxyCard onDirtyChange={handleProxyDirty} registerSave={(save) => { proxySaveRef.current = save; }} /></div></SettingsArea>
            <SettingsArea anchor="services-proxy-core"><div id="services-proxy-core" className="settings-anchor-block"><ProxyCoreCard onDirtyChange={handleProxyCoreDirty} registerSave={(save) => { proxyCoreSaveRef.current = save; }} /></div></SettingsArea>
            <SettingsArea anchor="services-backup"><div id="services-backup" className="settings-anchor-block"><BackupVaultCard /></div></SettingsArea>
          </>}
        </>} />}
        {tab === "media" && <MediaSettingsSection />}
        {tab === "push" && <VendorPushSection />}
        {tab === "users" && <UsersPanel currentUserId={user.id} />}
        {tab === "diagnostics" && <Diagnostics />}
        </div>
      </SettingsPanels>
    </div>
    {pendingLeave && <Modal title={t("account.leave.title")} onClose={() => setPendingLeave(null)}><div className="settings-leave-confirm"><p>{t("account.leave.body")}</p>{queueDirty && <p className="settings-help">{t("account.leave.queueNote")}</p>}<div className="sheet-actions"><GlassButton className="primary" disabled={savingLeave || queueDirty} onClick={() => { void confirmLeave(pendingLeave); }}>{savingLeave ? t("account.leave.saving") : t("account.leave.saveAndLeave")}</GlassButton><GlassButton disabled={savingLeave} onClick={() => leaveNow(pendingLeave)}>{t("account.leave.discard")}</GlassButton><GlassButton disabled={savingLeave} onClick={() => setPendingLeave(null)}>{t("account.leave.stay")}</GlassButton></div>{savingLeave && <p className="settings-help">{t("account.leave.savingHint")}</p>}</div></Modal>}
  </section>;
}

type LeaveTarget = { kind: "tab"; tab: Tab; anchor?: string; label?: MessageKey } | { kind: "route"; path: string };

function revealSettingAnchor(element: HTMLElement) {
  if (element instanceof HTMLDetailsElement) element.open = true;
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  element.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: element.offsetHeight > window.innerHeight / 2 ? "start" : "center" });
  element.classList.remove("settings-anchor-flash");
  void element.offsetWidth;
  element.classList.add("settings-anchor-flash");
  window.setTimeout(() => element.classList.remove("settings-anchor-flash"), 2400);
}

/** 界面语言（B1 全栈 i18n）：四语切换走偏好通道（乐观更新 + 会话防线），
 * 登录时随账号保存；旧服务端忽略该键时按 device-only 如实提示。 */
function LanguageCard({ preferences, onPreferences }: {
  preferences?: Preferences;
  onPreferences?: (patch: Partial<Preferences>) => void;
}) {
  const t = useT();
  const locale = useLocale();
  const persistence = useSyncExternalStore(
    (listener) => subscribeLocale(listener),
    () => i18nStore.languagePersistence,
  );
  const value = preferences?.ui_language && isUiLocale(preferences.ui_language) ? preferences.ui_language : locale;
  return (
    <section id="personal-language" className="settings-anchor-block">
      <div className="preference-heading"><div><h3>{t("settings.language.title")}<SettingsBetaBadge anchor="personal-language" /><SettingsHint label={t("settings.language.title")}>{t("settings.language.hint")}</SettingsHint></h3></div></div>
      <SettingsSegmented
        ariaLabel={t("settings.language.title")}
        value={value}
        options={UI_LOCALES.map((entry) => ({ value: entry, label: localeNativeName(entry) }))}
        onChange={(next) => onPreferences?.({ ui_language: next })}
      />
      {persistence === "device-only" && <small className="settings-field-hint" role="status">{t("settings.language.deviceOnly")}</small>}
    </section>
  );
}

/** 主题外观：12 套预设色板 + 液态玻璃材质 + 简洁片库卡片开关。（小寻定制入口已按需求移除；
 * 聊天里的一键应用主题不受影响，应用过的自定义主题保持生效直到改选预设。） */
function ThemePaletteCard({ preferences, onPreferences, canManage }: {
  preferences?: Preferences;
  onPreferences?: (patch: Partial<Preferences>) => void;
  canManage?: boolean;
}) {
  const t = useT();
  const snapshot = useSyncExternalStore(
    (listener) => themeStore.subscribe(listener),
    () => themeStore.snapshot,
  );
  const minimalCards = !!preferences?.library_minimal_cards;

  return (
    <div className="theme-palette-card">
      <LanguageCard preferences={preferences} onPreferences={onPreferences} />
      <section id="personal-theme" className="settings-anchor-block settings-personal-block">
        <div className="preference-heading"><div><h3>{t("account.theme.title")}<SettingsHint label={t("account.theme.title")}>{t("account.theme.subtitle")}</SettingsHint></h3></div></div>
        <div className="theme-palette-grid">
          {THEME_PALETTES.map((spec) => (
            <button key={spec.key} type="button" className={`theme-swatch${snapshot.key === spec.key ? " selected" : ""}`} onClick={() => themeStore.selectPalette(spec.key)} title={t(spec.nameKey)}>
              <span className="theme-swatch-circle" style={{ background: spec.primary, color: spec.onPrimary }}>{snapshot.key === spec.key && <Check size={20} />}</span>
              <b>{t(spec.nameKey)}</b>
            </button>
          ))}
          {snapshot.isCustom && (
            <button key="custom-active" type="button" className="theme-swatch selected" onClick={() => themeStore.applyCustom(snapshot.spec)} title={snapshot.spec.name}>
              <span className="theme-swatch-circle" style={{ background: snapshot.spec.primary, color: snapshot.spec.onPrimary }}><Check size={20} /></span>
              <b>{snapshot.spec.name}</b>
            </button>
          )}
        </div>
        <SettingsToggle label={t("account.minimalCards.title")} checked={minimalCards}
          hint={minimalCards ? t("account.minimalCards.hintOn") : t("account.minimalCards.hintOff")}
          onChange={checked => onPreferences?.({ library_minimal_cards: checked })} />
      </section>
      <div id="personal-font-size" className="settings-anchor-block"><FontSizeCard value={preferences?.ui_font_scale} onChange={(scale) => onPreferences?.({ ui_font_scale: scale })} /></div>
      <div id="personal-ui-font" className="settings-anchor-block"><FontPickerCard value={preferences?.ui_font} onPick={(id) => onPreferences?.({ ui_font: id })} canManage={canManage} /></div>
    </div>
  );
}

/** 界面字号: 85%-130% 连续可调, 拖动即时预览, 停止 500ms 后持久化。 */
function FontSizeCard({ value, onChange }: { value?: number; onChange: (scale: number) => void }) {
  const t = useT();
  const clamp = (input: number) => Math.min(1.3, Math.max(0.85, Math.round(input * 100) / 100));
  const [scale, setScale] = useState(() => clamp(typeof value === "number" ? value : 1));
  const commitTimer = useRef(0);
  useEffect(() => { setScale(clamp(typeof value === "number" ? value : 1)); }, [value]);
  const update = (next: number) => {
    const clamped = clamp(next);
    setScale(clamped);
    document.documentElement.style.setProperty("--app-font-zoom", String(clamped));
    window.clearTimeout(commitTimer.current);
    commitTimer.current = window.setTimeout(() => onChange(clamped), 500);
  };
  const percent = Math.round(scale * 100);
  return (
    <div className="font-size-card">
      <Type size={22} className="theme-glass-icon" />
      <div className="theme-glass-text">
        <b>{t("account.fontSize.title")} <em>{percent === 100 ? t("account.fontSize.standard") : `${percent}%`}</em><SettingsHint label={t("account.fontSize.title")}>{t("account.fontSize.hint")}</SettingsHint></b>
      </div>
      <div className="font-size-slider">
        <input type="range" min={0.85} max={1.3} step={0.05} value={scale} aria-label={t("account.fontSize.sliderAria")}
          onChange={(event) => update(Number(event.target.value))} />
        <div className="font-size-marks"><span>{t("account.fontSize.small")}</span><span>{t("account.fontSize.standard")}</span><span>{t("account.fontSize.large")}</span></div>
      </div>
      {scale !== 1 && <button type="button" className="font-size-reset" onClick={() => update(1)}>{t("account.fontSize.reset")}</button>}
    </div>
  );
}

/** 界面字体: 内建(系统栈 + 随站开源字体)与自定义上传; 预览悬停才注入 @font-face 按需下载。 */
function FontPickerCard({ value, onPick, canManage }: {
  value?: string;
  onPick: (id: string) => void;
  canManage?: boolean;
}) {
  const t = useT();
  const fonts = useQuery({ queryKey: ["ui-fonts"], queryFn: endpoints.uiFonts, staleTime: 60_000 });
  const input = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  // options 引用稳定: 字体预览注入 effect 以它为依赖, 每渲染新建数组会让
  // 该 effect 每渲染重跑(逐字注入虽幂等, 无必要)。
  const options: UiFontOption[] = useMemo(
    () => [...UI_FONTS, ...(fonts.data?.fonts || []).map(customFontOption)],
    [fonts.data],
  );
  // 内建字体的显示标签是 i18n 键（set.font.*）；上传字体的 name 是用户数据，原样展示。
  const fontLabel = (option: UiFontOption): string => (option.nameKey ? t(option.nameKey) : option.name || option.id);
  const fontNote = (option: UiFontOption): string => (option.noteKey ? t(option.noteKey) : "");
  const selected = value && options.some((option) => option.id === value) ? value : "default";
  // 预览子集共约 11KB: 打开选择器即全部注入, 每张卡立即以真实字形预览(无需悬停)。
  useEffect(() => { options.forEach(ensureUiFontPreviewFace); }, [options]);

  const upload = async (files: FileList | null) => {
    const file = files?.[0];
    if (!file) return;
    setError(""); setUploading(true);
    try {
      await endpoints.uploadUiFont(file);
      await fonts.refetch();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setUploading(false);
      if (input.current) input.current.value = "";
    }
  };

  const remove = async (id: string) => {
    setError("");
    try {
      await endpoints.deleteUiFont(id);
      if (value === id) onPick("default");
      await fonts.refetch();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  return (
    <div className="font-picker">
      <div className="font-picker-head"><b>{t("acct.fontUi.title")}<SettingsHint label={t("acct.fontUi.title")}>{t("acct.fontUi.subtitle")}</SettingsHint></b></div>
      <div className="font-picker-grid">
        {options.map((option) => (
          <button key={option.id} type="button" className={`font-option-card${selected === option.id ? " selected" : ""}`}
            onClick={() => onPick(option.id)}
            onMouseEnter={() => ensureUiFontFace(option)}
            onFocus={() => ensureUiFontFace(option)}
            title={`${fontLabel(option)} · ${fontNote(option)}`}>
            <span className="font-option-preview" style={{ fontFamily: uiFontPreviewStack(option) }}>{t("acct.fontUi.previewGlyph")}</span>
            <b>{fontLabel(option)}</b>
            {option.id !== "default" && !UI_FONTS.some((font) => font.id === option.id) && canManage &&
              <i className="font-option-remove" role="button" aria-label={t("acct.fontUi.removeFontAria", { name: fontLabel(option) })} onClick={(event) => { event.stopPropagation(); void remove(option.id); }}><X size={12} /></i>}
          </button>
        ))}
      </div>
      {canManage && <>
        <input ref={input} hidden type="file" accept=".ttf,.otf,.ttc,.woff,.woff2" onChange={(event) => void upload(event.target.files)} />
        <div className="font-picker-actions">
          <GlassButton disabled={uploading} onClick={() => input.current?.click()}>{uploading ? t("acct.fontUi.uploading") : t("acct.fontUi.uploadCustom")}</GlassButton>
          <SettingsHint label={t("acct.fontUi.uploadCustom")}>{t("acct.fontUi.formatsHelp")}</SettingsHint>
        </div>
      </>}
      {error && <div className="form-error">{error}</div>}
    </div>
  );
}

function Profile({ user, onLogout }: {
  user: User;
  onLogout: () => void;
}) {
  const t = useT();
  return <section className="settings-section">
    <div className="settings-section-head"><div><h2>{t("acct.profile.title")}</h2></div></div>
    <div className="settings-groups">
      <section id="profile-account" className="settings-anchor-block profile-account-block">
        <div className="profile-card"><div className="profile-avatar">{user.username.slice(0, 1).toUpperCase()}</div><div><strong>{user.username}</strong><p>{user.is_admin ? t("acct.profile.roleAdmin") : t("acct.profile.roleUser")} · {t("acct.profile.permCount", { count: user.permissions.length })}</p></div><GlassButton onClick={onLogout}><LogOut size={17} />{t("acct.profile.logout")}</GlassButton></div>
        <QrLoginProfileCard />
      </section>
      <div id="profile-email" className="settings-anchor-block"><EmailBindingCard /></div>
      <div id="profile-bangumi" className="settings-anchor-block"><BangumiAccountCard userId={user.id} /></div>
      <details id="profile-permissions" className="settings-anchor-block settings-personal-block">
        <summary>{t("acct.profile.permissionsTitle")}<SettingsHint label={t("acct.profile.permissionsTitle")}>{t("acct.profile.permissionsHint")}</SettingsHint></summary>
        <div className="permission-pills">{user.permissions.map((permission) => <span key={permission}>{permission}</span>)}</div>
      </details>
    </div>
  </section>;
}

/** bgm.tv 网页会话绑定卡: 浏览器无法跨域读取 bgm.tv cookie, 粘贴会话串绑定;
 *  也可在手机 App 内登录 Bangumi, 会话跟随账号全端共享。 */
export function BangumiAccountCard({ userId }: { userId: string }) {
  return <BangumiBinding key={userId} userId={userId} />;
}

function BangumiBinding({ userId }: { userId: string }) {
  const t = useT();
  const queryClient = useQueryClient();
  const session = useQuery({ queryKey: ["bgm-session", userId], queryFn: () => endpoints.bgmSession(userId), staleTime: 5 * 60 * 1000 });
  const [cookieText, setCookieText] = useState("");
  const [message, setMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const bound = Boolean(session.data?.bound);
  const invalidate = () => Promise.all([
    queryClient.invalidateQueries({ queryKey: ["bgm-session", userId] }),
    queryClient.invalidateQueries({ queryKey: ["bgm-comments", userId] }),
  ]);
  const bind = useMutation({
    mutationFn: () => endpoints.bgmUploadSession(cookieText.trim(), navigator.userAgent, userId),
    onSuccess: (data) => {
      setCookieText("");
      // bgm 会话与 UA 绑定: verified=false 说明 cookie 与本浏览器 UA 不匹配
      // (如从手机/其他浏览器复制的), 该会话无法用于发言/评分/同步
      setMessage(
        data.verified === false
          ? { kind: "error", text: tNow("acct.bangumi.unverifiedSession") }
          : { kind: "ok", text: data.nickname ? tNow("acct.bangumi.bindSuccessNickname", { nickname: data.nickname }) : tNow("acct.bangumi.bindSuccess") },
      );
      void invalidate();
    },
    onError: (error) => setMessage({ kind: "error", text: error instanceof Error ? error.message : String(error) }),
  });
  const unbind = useMutation({
    mutationFn: () => endpoints.bgmUnbindSession(userId),
    onSuccess: () => {
      setMessage({ kind: "ok", text: tNow("acct.bangumi.unbindSuccess") });
      void invalidate();
    },
    onError: (error) => setMessage({ kind: "error", text: error instanceof Error ? error.message : String(error) }),
  });
  return <div className="qr-profile-card bangumi-account-card">
    <span className="profile-avatar">{bound && session.data?.avatar ? <img src={session.data.avatar} alt="" loading="lazy" /> : "B"}</span>
    <div>
      <h3>{t("acct.bangumi.title")}{bound && session.data?.nickname ? t("acct.bangumi.titleNickname", { nickname: session.data.nickname }) : ""}
        <SettingsHint label={t("acct.bangumi.title")}>{bound ? t("acct.bangumi.boundDesc") : t("acct.bangumi.notBoundDesc")}</SettingsHint>
      </h3>
      {session.isPending ? <p role="status">{t("acct.bangumi.checking")}</p>
        : session.isError ? <GlassButton disabled={session.isFetching} onClick={() => void session.refetch()}>{t("acct.bangumi.retryStatus")}</GlassButton>
          : <>
            {!bound && <div className="bangumi-bind-form">
              <input type="password" spellCheck={false} value={cookieText} aria-label={t("acct.bangumi.cookiePlaceholder")} placeholder={t("acct.bangumi.cookiePlaceholder")} autoComplete="off" onChange={(event) => setCookieText(event.target.value)} />
              <SettingsHint label={t("acct.bangumi.cookiePlaceholder")}>{t("acct.bangumi.cookieHelp")}</SettingsHint>
              <GlassButton className="primary" disabled={!cookieText.trim() || bind.isPending} onClick={() => bind.mutate()}>{bind.isPending ? t("acct.common.binding") : t("acct.bangumi.bind")}</GlassButton>
            </div>}
          </>}
    </div>
    {session.isSuccess && bound && <GlassButton disabled={unbind.isPending} onClick={() => { if (window.confirm(t("acct.bangumi.unbindConfirm"))) unbind.mutate(); }}>{unbind.isPending ? t("acct.common.unbinding") : t("acct.common.unbind")}</GlassButton>}
    {message && <p className={message.kind === "ok" ? "success-note" : "form-error"} role="status">{message.text}</p>}
  </div>;
}

let providerIdSeq = 0;
function newProviderId(): string {
  providerIdSeq += 1;
  return `fb-${Date.now().toString(36)}-${providerIdSeq}`;
}

export function settingsFormDirty(form: Record<string, any> | null, snapshot: string,
  sections?: readonly string[],
  compact?: (section: string, value: Record<string, any>) => Record<string, unknown>): boolean {
  if (!snapshot) return false;
  // 提供区块清单时按"本组件实际保存的区块"逐块比较, 两侧都经 compactSettings
  // 归一化 (与服务端保存载荷同口径): 整文档字符串比较曾因其他区块的服务端
  // 规范化/漂移 (masked 凭据、废弃键删除、新字段) 产生永远消不掉的假脏——
  // 保存成功后脏条目仍然卡死 (生产截图实证)。
  if (!sections?.length || !compact) {
    return JSON.stringify(form ?? {}) !== snapshot;
  }
  let saved: Record<string, any> | null = null;
  try {
    saved = JSON.parse(snapshot);
  } catch {
    return true;
  }
  return sections.some((key) => JSON.stringify(compact(key, form?.[key] ?? {}))
    !== JSON.stringify(compact(key, saved?.[key] ?? {})));
}

/** 追番推送(厂商通道): 服务端随时可配的 Mi/OPPO/vivo 密钥; 已配置任一家即
 *  server_ready, 客户端(安卓/iOS)把追番更新提醒标记为厂商推送可用。密钥留空
 *  表示保留已有值, 保存后响应只回脱敏布尔。 */
function VendorPushSection() {
  const t = useT();
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ["push-status"], queryFn: endpoints.pushStatus });
  const [draft, setDraft] = useState<Record<string, Record<string, string>>>({});
  const [savedNote, setSavedNote] = useState("");
  const save = useMutation({
    mutationFn: () => endpoints.savePushConfig(draft),
    onSuccess: () => {
      setDraft({});
      setSavedNote(tNow("acct.push.savedNote"));
      queryClient.invalidateQueries({ queryKey: ["push-status"] });
    },
    onError: () => setSavedNote(""),
  });
  const providers = status.data?.providers;
  const setField = (provider: string, field: string, text: string) =>
    setDraft((current) => ({ ...current, [provider]: { ...(current[provider] || {}), [field]: text } }));
  const hasDraft = Object.values(draft).some((fields) => Object.values(fields).some((text) => text.length > 0));
  const fieldRow = (provider: string, field: string, label: string, configured?: boolean) => (
    <SettingsField hint={t("set.help.key")} label={configured === undefined ? label : configured ? t("acct.push.fieldConfigured", { label }) : t("acct.push.fieldNotConfigured", { label })}>
      <input
        type="password"
        autoComplete="off"
        placeholder={configured ? t("acct.common.keepEmpty") : t("acct.push.enterSecret")}
        value={draft[provider]?.[field] || ""}
        onChange={(event) => setField(provider, field, event.target.value)}
      />
    </SettingsField>
  );
  return <section className="settings-section">
    <div className="settings-section-head"><div><h2>{t("acct.push.title")}<SettingsHint label={t("acct.push.title")}>{t("acct.push.sdkHelp")}</SettingsHint></h2></div>{hasDraft && <GlassButton className="primary" disabled={save.isPending} onClick={() => save.mutate()}><Save size={17} />{save.isPending ? t("acct.common.saving") : t("acct.common.save")}</GlassButton>}</div>
    <div className="settings-status-stack">
      {status.isLoading && <Skeleton lines={5} />}
      {status.data && !providers && <p className="settings-help">{status.data.server_ready ? t("acct.push.readyHint") : t("acct.push.notReadyHint")}</p>}
      {providers && <p role="status" className="settings-help">{t("acct.push.statusLine", { xiaomi: providers.xiaomi?.app_secret ? t("acct.push.configured") : t("acct.push.notConfigured"), oppo: providers.oppo?.app_key ? t("acct.push.configured") : t("acct.push.notConfigured"), vivo: providers.vivo?.app_id ? t("acct.push.configured") : t("acct.push.notConfigured") })}</p>}
    </div>
    <div className="settings-groups">
      <SettingGroup id="push-xiaomi" icon={<Bell size={18} />} title={t("acct.push.xiaomiTitle")} description={t("acct.push.xiaomiDesc")}>
        {fieldRow("xiaomi", "app_secret", "App Secret", providers?.xiaomi?.app_secret)}
      </SettingGroup>
      <SettingGroup id="push-oppo" icon={<Bell size={18} />} title={t("acct.push.oppoTitle")} description={t("acct.push.oppoDesc")}>
        {fieldRow("oppo", "app_key", "App Key", providers?.oppo?.app_key)}
        {fieldRow("oppo", "app_master_secret", "Master Secret", providers?.oppo?.app_master_secret)}
      </SettingGroup>
      <SettingGroup id="push-vivo" icon={<Bell size={18} />} title={t("acct.push.vivoTitle")} description={t("acct.push.vivoDesc")}>
        {fieldRow("vivo", "app_id", "App ID", providers?.vivo?.app_id)}
        {fieldRow("vivo", "app_key", "App Key", providers?.vivo?.app_key)}
        {fieldRow("vivo", "app_secret", "App Secret", providers?.vivo?.app_secret)}
      </SettingGroup>
    </div>
    <div className="settings-status-stack">
      {save.isError && <div className="form-error">{save.error instanceof Error ? save.error.message : String(save.error)}</div>}
      {savedNote && <div className="success-note">{savedNote}</div>}
    </div>
  </section>;
}

const AISUBS_FONT_LANGUAGES: Array<{ key: string; label: MessageKey }> = [
  { key: "zh", label: "acct.sub.fontLangZh" },
  { key: "ja", label: "acct.sub.fontLangJa" },
  { key: "ko", label: "acct.sub.fontLangKo" },
  { key: "en", label: "acct.sub.fontLangEn" },
];

function FontPicker({ label, value, fonts, allowInherit = false, inheritLabel, onChange }: {
  label: string; value: string; fonts: FontEntry[]; allowInherit?: boolean; inheritLabel?: string; onChange: (value: string) => void;
}) {
  const t = useT();
  const resolvedInheritLabel = inheritLabel ?? t("acct.font.followDefault");
  const known = fonts.some((font) => font.family === value);
  const options = [
    ...(allowInherit ? [{ value: "", label: resolvedInheritLabel, hint: t("acct.font.inheritHint") }] : []),
    ...fonts.filter((font) => font.family).map((font) => ({ value: font.family || "", label: font.name || font.family || "", hint: font.source === "system" ? t("acct.common.systemSource") : t("acct.common.importedSource") })),
    ...(value && !known ? [{ value, label: t("acct.font.missingFallback", { name: value }), hint: t("acct.font.currentSavedHint") }] : []),
  ];
  return <SettingsSelect label={label} hint={inheritLabel ? t("acct.sub.fontsDesc") : t("acct.sub.perLanguageFontsHint")} ariaLabel={label} value={value} options={options} onChange={onChange} placeholder={t("acct.font.selectPlaceholder")} searchable />;
}

function SettingGroup({ id, icon, title, description, actions, children }: {
  id: string;
  icon?: React.ReactNode;
  title: string;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  children: React.ReactNode;
}) {
  return <SettingsArea anchor={id}><section id={id} className="settings-group">
    <header className="settings-group-head">
      <div className="settings-group-title">
        {icon && <span className="settings-group-icon">{icon}</span>}
        <div><h3>{title}<SettingsBetaBadge anchor={id} /><SettingsHint label={title}>{description}</SettingsHint></h3></div>
      </div>
      {actions && <div className="settings-group-actions">{actions}</div>}
    </header>
    <div className="settings-group-body">{children}</div>
  </section></SettingsArea>;
}

/** 字幕字体库：拖拽/批量导入 + 当前字体列表。嵌入字幕设置，不再单独占用一个页签。 */
function FontLibraryPanel() {
  const t = useT();
  const settingsQuery = useQuery({ queryKey: ["settings"], queryFn: endpoints.settings });
  const input = useRef<HTMLInputElement>(null);
  const [progress, setProgress] = useState(0);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [dragging, setDragging] = useState(false);
  const fonts = useMemo<FontEntry[]>(() => (settingsQuery.data?.subtitles?.fonts || []) as FontEntry[], [settingsQuery.data]);
  const upload = async (files: FileList | null) => {
    if (!files?.length) return;
    setError(""); setMessage(""); setProgress(0);
    try {
      for (let index = 0; index < files.length; index += 1) {
        const file = files[index];
        await new Promise<void>((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          xhr.open("POST", `/api/settings/subtitle-fonts/upload?filename=${encodeURIComponent(file.name)}&conflict=keep`);
          xhr.upload.onprogress = (event) => { if (event.lengthComputable) setProgress(((index + event.loaded / event.total) / files.length) * 100); };
          xhr.onload = () => xhr.status >= 200 && xhr.status < 300 ? resolve() : reject(new Error(xhr.responseText || `HTTP ${xhr.status}`));
          xhr.onerror = () => reject(new Error(tNow("acct.fontLib.uploadDisconnected")));
          xhr.send(file);
        });
      }
      setProgress(100);
      setMessage(tNow("acct.fontLib.importDone", { count: files.length }));
      await settingsQuery.refetch();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  };
  return <div className="font-library-panel">
    <input ref={input} hidden type="file" multiple accept=".ttf,.otf,.ttc,.woff,.woff2,.zip" onChange={(event) => void upload(event.target.files)} />
    <div className="font-library-head">
      <div><b>{t("acct.fontLib.title")}<SettingsHint label={t("acct.fontLib.title")}>{t("acct.fontLib.subtitle")}</SettingsHint></b></div>
      <GlassButton onClick={() => input.current?.click()}><FolderUp size={17} />{t("acct.fontLib.batchImport")}</GlassButton>
    </div>
    <button
      type="button"
      className={`font-dropzone${dragging ? " over" : ""}`}
      onClick={() => input.current?.click()}
      onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
      onDragLeave={() => setDragging(false)}
      onDrop={(event) => { event.preventDefault(); setDragging(false); void upload(event.dataTransfer.files); }}
    >
      <FolderUp size={22} />
      <span><b>{t("acct.fontLib.dropzoneTitle")}</b><small>{t("acct.fontLib.dropzoneHint")}</small></span>
    </button>
    {progress > 0 && <ProgressBar value={progress / 100} label={t("acct.fontLib.uploadProgress", { percent: Math.round(progress) })} />}
    {message && <div className="success-note">{message}</div>}
    {error && <div className="form-error">{error}</div>}
    <div className="font-library">{fonts.map((font) => <div key={`${font.source}-${font.id || font.name}`}><b>{font.family || font.name}</b><span>{font.source === "system" ? t("acct.common.systemSource") : t("acct.common.importedSource")}</span></div>)}</div>
    {!fonts.length && <p className="settings-help">{t("acct.fontLib.emptyHint")}</p>}
  </div>;
}

function SettingsForm({ section, mergedSections, servicesExtras, onDirtyChange, registerSave }: {
  section: SettingsSection;
  mergedSections?: SettingsSection[];
  servicesExtras?: React.ReactNode;
  onDirtyChange?: (dirty: boolean) => void;
  registerSave?: (save: () => Promise<unknown>) => void;
}) {
  const t = useT();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const settings = useQuery({ queryKey: ["settings"], queryFn: endpoints.settings });
  const [form, setForm] = useState<Record<string, any>>({});
  const [savedSnapshot, setSavedSnapshot] = useState("");
  // 字体库上传等同页操作会 refetch ["settings"]: 未保存的编辑草稿不得被服务端数据覆盖。
  // 保存成功后表单与快照一致, 该 effect 仍会正常把表单重置到最新已保存值。
  const draftRef = useRef<{ form: Record<string, any>; savedSnapshot: string }>({ form: {}, savedSnapshot: "" });
  useEffect(() => { draftRef.current = { form, savedSnapshot }; });
  const onDirtyChangeRef = useRef(onDirtyChange);
  const registerSaveRef = useRef(registerSave);
  useEffect(() => { onDirtyChangeRef.current = onDirtyChange; });
  useEffect(() => { registerSaveRef.current = registerSave; });
  useEffect(() => {
    if (settings.data) {
      const { form: currentForm, savedSnapshot: currentSnapshot } = draftRef.current;
      if (currentSnapshot && JSON.stringify(currentForm) !== currentSnapshot) return;
      setForm(settings.data);
      setSavedSnapshot(JSON.stringify(settings.data));
    }
  }, [settings.data]);
  const sections = mergedSections?.length ? [section, ...mergedSections] : [section];
  const includesAisubs = sections.includes("aisubs");
  const includesHardsub = sections.includes("hardsub");
  const hardsubValue = (form.hardsub || {}) as Record<string, any>;
  const updateHardsub = (key: string, next: unknown) => setForm((current) => ({ ...current, hardsub: { ...(current.hardsub || {}), [key]: next } }));
  const value = form[section] || {};
  const aisubsValue = form.aisubs || {};
  const visionQuery = useQuery({ queryKey: ["agent-vision"], queryFn: endpoints.agentVision, enabled: section === "ai" });
  const visionProbe = useMutation({ mutationFn: () => endpoints.probeAgentVision(), onSuccess: () => queryClient.invalidateQueries({ queryKey: ["agent-vision"] }) });
  const saveCurrentSettings = async () => {
    const previousServices = savedSnapshot ? JSON.parse(savedSnapshot).services || {} : {};
    const qbConnectionChanged = sections.includes("services") && ["qb_url", "qb_username", "qb_password"].some((key) => Object.hasOwn(value, key) && value[key] !== previousServices[key]);
    const payload = Object.fromEntries(sections.map((key) => [key, compactSettings(key, form[key] || {})]));
    const result = await endpoints.saveSettings(payload);
    if (qbConnectionChanged) await queryClient.invalidateQueries({ queryKey: QB_QUEUE_POLICY_QUERY_KEY });
    return result;
  };
  const save = useMutation({
    mutationFn: saveCurrentSettings,
    onSuccess: (result) => {
      // 已保存的区块立即用服务端脱敏结果替换：清除密码框里的明文，并把
      // 快照推进到该结果。未保存的其他区块草稿保持不变。
      setForm((current) => {
        const next = { ...current };
        for (const key of sections) next[key] = result[key] ?? {};
        return next;
      });
      setSavedSnapshot(JSON.stringify(result));
      queryClient.setQueryData(["settings"], result);
      queryClient.invalidateQueries({ queryKey: ["settings"] });
      // 首次绑定/更换模型后立即探测图片能力(兼连通性测试), 判定缓存供 Agent 页显隐附图入口。
      if (section === "ai") void endpoints.probeAgentVision().then(() => queryClient.invalidateQueries({ queryKey: ["agent-vision"] })).catch(() => undefined);
    },
  });
  // 脏检测：表单与最近一次服务端快照不一致即视为有未保存修改；保存成功后
  // invalidate 触发重取，快照随之更新，脏状态自动归零。
  const dirty = settingsFormDirty(form, savedSnapshot, sections,
    compactSettings as (section: string, value: Record<string, any>) => Record<string, unknown>);
  useEffect(() => { onDirtyChangeRef.current?.(dirty); }, [dirty]);
  useEffect(() => { registerSaveRef.current?.(() => save.mutateAsync()); });
  useEffect(() => () => onDirtyChangeRef.current?.(false), []);
  const testAi = useMutation({ mutationFn: () => api<Record<string, any>>("/api/settings/test-ai", { method: "POST", body: JSON.stringify({ ai: compactSettings("ai", value) }) }) });
  const testDanmaku = useMutation({ mutationFn: () => api<Record<string, any>>("/api/settings/test-danmaku", { method: "POST", body: "{}" }) });
  // allowFailedResult: 测试未全部通过时服务端仍返回 200 + ok=false + 逐卡 results,
  // 必须当数据接住(否则 api() 抛错, 各模型的结果到不了卡片)。
  const testAisubs = useMutation({ mutationFn: () => api<Record<string, any>>("/api/v1/aisubs/test", { method: "POST", allowFailedResult: true, body: JSON.stringify(compactSettings("aisubs", aisubsValue)) }) });
  const aisubsUsage = useQuery({ queryKey: ["aisubs-usage"], queryFn: () => api<Record<string, any>>("/api/v1/aisubs/usage"), enabled: includesAisubs });
  const testTmdb = useMutation({
    mutationFn: async () => {
      await endpoints.saveSettings({ metadata: compactSettings("metadata", value) });
      return endpoints.testTmdb();
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["settings"] }),
  });
  // ===== AI 提供商卡片：主 AI + 有序备用，拖拽调整优先级 =====
  const [dragId, setDragId] = useState<string | null>(null);
  const [dragOverId, setDragOverId] = useState<string | null>(null);
  const dragIndexRef = useRef<number | null>(null);
  const providerCards: Record<string, any>[] = value.providers?.length
    ? value.providers
    : [{ id: "primary", base_url: value.base_url || "", model: value.model || "", enabled: true, api_key_set: Boolean(value.api_key_set) }];
  const updateProviders = (next: Record<string, any>[]) => update("providers", next);
  const updateProvider = (index: number, patch: Record<string, unknown>) => {
    update("providers", providerCards.map((card, i) => (i === index ? { ...card, ...patch } : card)));
  };
  const reorderProvider = (from: number, to: number) => {
    const list = [...providerCards];
    const [moved] = list.splice(from, 1);
    list.splice(to, 0, moved);
    updateProviders(list);
  };
  const addProvider = () => {
    if (providerCards.length >= 6) return;
    updateProviders([...providerCards, { id: newProviderId(), base_url: "", model: "", api_key: "", enabled: true }]);
  };
  // OpenList 连接测试：先保存当前表单再真实登录一次，给设置页一个可信的「已连接」标识。
  const testOpenlist = useMutation({
    mutationFn: async () => {
      await saveCurrentSettings();
      return api<Record<string, any>>("/api/v1/quark/openlist/test", { method: "POST", body: "{}" });
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["settings"] }),
  });
  const repairOpenlist = useMutation({
    mutationFn: () => api<Record<string, any>>("/api/v1/quark/openlist/repair", { method: "POST", body: "{}" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["settings"] }),
  });
  const rawResourceSites: unknown = value.resource_sites;
  const resourceSites = Array.isArray(rawResourceSites)
    ? rawResourceSites.filter((entry: unknown): entry is string => typeof entry === "string").join("\n")
    : "https://bangumi.moe/\nhttps://acg.rip/\nhttps://share.dmhy.org/";
  const update = (key: string, next: unknown) => setForm((current) => ({ ...current, [section]: { ...(current[section] || {}), [key]: next } }));
  const updateAisubs = (key: string, next: unknown) => setForm((current) => ({ ...current, aisubs: { ...(current.aisubs || {}), [key]: next } }));
  const aisubsProvider = String(aisubsValue.provider || "openrouter");
  // ===== 语音识别多模型卡片：主模型 + 有序备用，拖拽调整优先级（仿 AI 提供商卡）=====
  const aisubsCards: Record<string, any>[] = aisubsValue.providers?.length
    ? aisubsValue.providers
    : [{ id: "primary", provider: aisubsProvider, base_url: aisubsValue.base_url || "", model: aisubsValue.model || "", enabled: true, api_key_set: Boolean(aisubsValue.api_key_set) }];
  // 卡片改动实时镜像 0 号到顶层 provider/base_url/model: 保存载荷与「测试连接」
  // 的平铺字段、脏检测和服务端镜像保持三方一致(密钥仍只随卡片提交)。
  const updateAisubsCards = (next: Record<string, any>[]) => setForm((current) => {
    const draft: Record<string, any> = { ...(current.aisubs || {}), providers: next };
    const head = next[0];
    if (head) {
      draft.provider = String(head.provider || draft.provider || "openrouter");
      draft.base_url = String(head.base_url || "");
      draft.model = String(head.model || "");
    }
    return { ...current, aisubs: draft };
  });
  const updateAisubsCard = (index: number, patch: Record<string, unknown>) => {
    updateAisubsCards(aisubsCards.map((card, i) => (i === index ? { ...card, ...patch } : card)));
  };
  const reorderAisubsCard = (from: number, to: number) => {
    const list = [...aisubsCards];
    const [moved] = list.splice(from, 1);
    list.splice(to, 0, moved);
    updateAisubsCards(list);
  };
  const addAisubsCard = () => {
    if (aisubsCards.length >= AISUBS_MODEL_LIMIT) return;
    updateAisubsCards([...aisubsCards, { id: newProviderId(), provider: "openrouter", base_url: AISUBS_PROVIDER_DEFAULTS.openrouter, model: AISUBS_PROVIDER_MODELS.openrouter, api_key: "", enabled: true }]);
  };
  const updateAisubsCardProvider = (index: number, next: string) => {
    const card = aisubsCards[index] || {};
    const previous = String(card.provider || "openrouter");
    const patch: Record<string, any> = { provider: next };
    // Base URL/模型为空、仍是另一家默认值、或仍是任一平台默认值时联动切换; 显式自定义值不动。
    const base = String(card.base_url || "");
    if (!base || base === AISUBS_PROVIDER_DEFAULTS[previous] || Object.values(AISUBS_PROVIDER_DEFAULTS).includes(base)) patch.base_url = AISUBS_PROVIDER_DEFAULTS[next];
    const model = String(card.model || "");
    if (!model || model === AISUBS_PROVIDER_MODELS[previous] || Object.values(AISUBS_PROVIDER_MODELS).includes(model)) patch.model = AISUBS_PROVIDER_MODELS[next];
    updateAisubsCard(index, patch);
  };
  // 「测试连接」逐个测试清单里的全部模型: 每张卡片显示自己的结果(按 id 对应,
  // 旧单模型响应不带 id 时按顺序)。只有一个模型时不重复显示, 只保留下方汇总行。
  const aisubsTestResults: Record<string, any>[] = Array.isArray(testAisubs.data?.results) ? testAisubs.data?.results : [];
  const aisubsCardResult = (card: Record<string, any>, index: number): Record<string, any> | null =>
    aisubsTestResults.find((entry) => entry?.id && entry.id === card.id) || aisubsTestResults[index] || null;
  const renderAisubsCardResult = (card: Record<string, any>, index: number) => {
    if (aisubsCards.length <= 1) return null;
    if (testAisubs.isPending) return <p className="settings-help">{t("acct.sub.testingModel")}</p>;
    const result = aisubsCardResult(card, index);
    if (!result) return null;
    return result.ok
      ? <div className="success-note">{t("acct.sub.cardTestOk", { ms: Number(result.elapsed_ms || 0) })}{result.enabled === false ? t("acct.sub.testOkDisabled") : ""}</div>
      : <div className="form-error">{t("acct.sub.testFailWith", { message: String(result.message || t("acct.sub.unknownError")) })}</div>;
  };
  const aisubsFonts = (aisubsValue.fonts && typeof aisubsValue.fonts === "object" && !Array.isArray(aisubsValue.fonts) ? aisubsValue.fonts : {}) as Record<string, string>;
  const subtitleFonts = ((settings.data?.subtitles?.fonts as FontEntry[] | undefined) || []).filter((font) => font.family);
  const uploadedSubtitleFonts = subtitleFonts.filter((font) => font.source === "uploaded");
  const updateAisubsFont = (language: string, family: string) => {
    const next = { ...aisubsFonts };
    if (family) next[language] = family;
    else delete next[language];
    updateAisubs("fonts", next);
  };
  const title = section === "ai" ? t("acct.form.title.ai") : section === "subtitles" ? (includesAisubs ? t("acct.form.title.subtitlesFull") : t("acct.form.title.subtitles")) : section === "danmaku" ? t("acct.form.title.danmaku") : section === "metadata" ? t("acct.form.title.metadata") : t("acct.form.title.services");
  const independent = useIndependentPane();
  return <section className="settings-section">
    <div className="settings-section-head">
      <h2>{title}</h2>
      {!independent && <GlassButton className="primary" disabled={settings.isLoading || save.isPending} onClick={() => save.mutate()}><Save size={17} />{save.isPending ? t("acct.common.saving") : t("acct.common.save")}</GlassButton>}
    </div>
    <SettingsPanelTabs />
    <div className="settings-groups">
      {settings.isLoading ? <Skeleton lines={8} /> : <>

      {section === "ai" && <>
        <SettingGroup id="ai-general" icon={<Bot size={18} />} title={t("acct.ai.capabilitiesTitle")}>
          <SettingsToggle label={t("acct.ai.enableToggle")} hint={t("acct.form.desc.ai")} checked={!!value.enabled} onChange={(checked) => update("enabled", checked)} />
          <SettingsToggle label={t("acct.ai.episodeMappingToggle")} hint={t("set.help.episode")} checked={value.episode_mapping_enabled !== false} onChange={(checked) => update("episode_mapping_enabled", checked)} />
          <SettingsToggle id="ai-frame-identify" label={t("acct.ai.frameIdentifyToggle")} hint={t("set.help.frame")} checked={value.scrape_frame_identify === true} onChange={(checked) => update("scrape_frame_identify", checked)} />
          <SettingsSelect
            id="ai-file-approval"
            label={t("acct.ai.fileApprovalLabel")} hint={t("acct.ai.fileApprovalHelp")}
            ariaLabel={t("acct.ai.fileApprovalLabel")}
            value={String(value.agent_file_approval_mode || "manual")}
            options={[
              { value: "manual", label: t("acct.ai.approvalManual"), hint: t("acct.ai.approvalManualHint") },
              { value: "ai", label: t("acct.ai.approvalAi"), hint: t("acct.ai.approvalAiHint"), betaAnchor: "ai-file-approval" },
            ]}
            onChange={(next) => update("agent_file_approval_mode", next)}
          />
          <SettingsSelect
            id="ai-download-delete-approval"
            label={t("acct.ai.downloadDeleteApprovalLabel")} hint={t("acct.ai.downloadDeleteApprovalHelp")}
            ariaLabel={t("acct.ai.downloadDeleteApprovalLabel")}
            value={String(value.agent_download_delete_approval_mode || "manual")}
            options={[
              { value: "manual", label: t("acct.ai.approvalManual"), hint: t("acct.ai.deleteApprovalManualHint") },
              { value: "ai", label: t("acct.ai.approvalAi"), hint: t("acct.ai.approvalAiHint"), betaAnchor: "ai-download-delete-approval" },
            ]}
            onChange={(next) => update("agent_download_delete_approval_mode", next)}
          />
        </SettingGroup>

        <SettingGroup id="ai-providers" icon={<Sparkles size={18} />} title={t("acct.ai.providersTitle")} description={<>{t("acct.ai.providersDesc")} {t("acct.ai.fallbackHelp")}</>} actions={<GlassButton type="button" disabled={providerCards.length >= 6} onClick={addProvider}><Plus size={15} />{t("acct.ai.addFallback")}</GlassButton>}>
          <div className="ai-provider-section">
            {providerCards.map((card, index) => <div key={card.id} className={`ai-provider-card${dragId === card.id ? " dragging" : ""}${dragOverId === card.id && dragId !== card.id ? " drag-over" : ""}`} draggable={dragId === card.id} onDragStart={(event) => { dragIndexRef.current = index; event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", card.id); }} onDragOver={(event) => { event.preventDefault(); setDragOverId(card.id); const from = dragIndexRef.current; if (from === null || from === index) return; reorderProvider(from, index); dragIndexRef.current = index; }} onDragEnd={() => { setDragId(null); setDragOverId(null); dragIndexRef.current = null; }} onDrop={(event) => event.preventDefault()}>
              <span className="ai-card-handle" title={t("acct.common.dragPriorityTitle")} onPointerDown={() => setDragId(card.id)}><GripVertical size={16} /></span>
              <div className="ai-card-main">
                <div className="ai-card-head"><b>{index === 0 ? t("acct.ai.primaryCard") : t("acct.ai.fallbackCard", { index })}</b><label className="ai-card-enabled"><input type="checkbox" checked={card.enabled !== false} onChange={(event) => updateProvider(index, { enabled: event.target.checked })} />{t("acct.common.enable")}<SettingsHint label={t("acct.common.enable")}>{t("set.help.enabledModel")}</SettingsHint></label>{providerCards.length > 1 && <button type="button" className="ai-card-remove" aria-label={t("acct.ai.removeCardAria")} onClick={() => updateProviders(providerCards.filter((_, i) => i !== index))}><X size={15} /></button>}</div>
                <SettingsField label={t("acct.ai.baseUrlLabel")} hint={t("set.help.api")}><input value={card.base_url || ""} placeholder="https://api.example.com/v1" onChange={(event) => updateProvider(index, { base_url: event.target.value })} /></SettingsField>
                <SettingsField label={t("acct.ai.modelLabel")} hint={t("set.help.model")}><input value={card.model || ""} onChange={(event) => updateProvider(index, { model: event.target.value })} /></SettingsField>
                <SettingsField label="API Key" hint={t("set.help.key")}><SettingsSecretInput value={card.api_key || ""} placeholder={card.api_key_set ? t("acct.common.keepEmpty") : t("acct.common.enterApiKey")} ariaLabel={t("acct.ai.apiKeyAria", { index: index + 1 })} onChange={(text) => updateProvider(index, { api_key: text })} /></SettingsField>
                <label className="ai-card-proxy"><input type="checkbox" checked={!!card.use_proxy} disabled={!settings.data?.ai?.proxy_available && !card.use_proxy} onChange={(event) => updateProvider(index, { use_proxy: event.target.checked })} />{t("acct.ai.useProxy")}<SettingsHint label={t("acct.ai.useProxy")}>{settings.data?.ai?.proxy_available ? t("acct.ai.proxyAvailableHelp") : card.use_proxy ? t("acct.ai.proxyKeptHelp") : t("acct.ai.proxyRequiredHelp")}</SettingsHint></label>
              </div>
            </div>)}
          </div>
          <div className="settings-test-row">
            <GlassButton disabled={testAi.isPending} onClick={() => testAi.mutate()}><TestTube2 size={17} />{testAi.isPending ? t("acct.ai.testing") : t("acct.ai.testModel")}</GlassButton>
            <GlassButton disabled={visionProbe.isPending} onClick={() => visionProbe.mutate()}><Eye size={17} />{visionProbe.isPending ? t("acct.ai.probingVision") : t("acct.ai.probeVision")}</GlassButton>
          </div>
          {testAi.isSuccess && <div className="success-note">{testAi.data.message || t("acct.ai.testOk", { ms: testAi.data.elapsed_ms || "-" })}</div>}
          {testAi.error && <div className="form-error">{testAi.error instanceof Error ? testAi.error.message : String(testAi.error)}</div>}
          <p className="settings-help">{visionProbe.isSuccess ? (visionProbe.data?.capable ? t("acct.ai.visionOkEntry", { model: visionProbe.data?.model || "" }) : t("acct.ai.visionNoDetail", { detail: visionProbe.data?.detail || t("acct.ai.visionUnknown") })) : visionQuery.data?.capable === true ? t("acct.ai.visionOkQuiet") : visionQuery.data?.capable === false ? t("acct.ai.visionNoOptional", { detail: visionQuery.data?.detail ? t("acct.ai.detailParens", { detail: visionQuery.data.detail }) : "" }) : t("acct.ai.visionNotTested")}</p>
        </SettingGroup>

        <SettingGroup id="ai-resources" icon={<SearchCheck size={18} />} title={t("acct.ai.resourcesTitle")} description={t("acct.ai.resourcesDesc")}>
          <SettingsField label={t("acct.ai.resourceSitesLabel")} hint={<>{t("acct.ai.queryPlaceholderHelp1")}{"{query}"}{t("acct.ai.queryPlaceholderHelp2")}</>}><textarea rows={4} value={resourceSites} onChange={(event) => update("resource_sites", event.target.value.split(/\r?\n/).map((entry) => entry.trim()).filter(Boolean))} /></SettingsField>
        </SettingGroup>

        <SettingGroup id="ai-prompts" icon={<Type size={18} />} title={t("acct.ai.promptsTitle")} description={t("acct.ai.promptsDesc")}>
          <SettingsField label={t("acct.ai.groupPromptLabel")} hint={t("acct.ai.promptsHelp")}><textarea rows={5} placeholder={t("acct.ai.promptPlaceholder")} value={value.follow_group_prompt || ""} onChange={(event) => update("follow_group_prompt", event.target.value)} /></SettingsField>
          <SettingsField label={t("acct.ai.rssPromptLabel")} hint={t("acct.ai.promptsHelp")}><textarea rows={5} placeholder={t("acct.ai.promptPlaceholder")} value={value.follow_translate_prompt || ""} onChange={(event) => update("follow_translate_prompt", event.target.value)} /></SettingsField>
        </SettingGroup>
      </>}

      {section === "subtitles" && <>
        <SettingGroup id="subtitles-source" icon={<Captions size={18} />} title={t("acct.sub.osTitle")}>
          <SettingsToggle label={t("acct.sub.osEnable")} hint={t("acct.sub.osDesc")} checked={!!value.opensubtitles_enabled} onChange={(checked) => update("opensubtitles_enabled", checked)} />
          <SettingsField label="OpenSubtitles API" hint={t("set.help.api")}><input value={value.opensubtitles_base_url || ""} placeholder="https://api.opensubtitles.com/api/v1" onChange={(event) => update("opensubtitles_base_url", event.target.value)} /></SettingsField>
          <SettingsSecretField hint={t("set.help.key")} label={value.opensubtitles_api_key_set ? t("acct.sub.osKeyConfigured") : t("acct.sub.osKeyLabel")} value={String(value.opensubtitles_api_key ?? "")} onChange={(text) => update("opensubtitles_api_key", text)} />
        </SettingGroup>

        {includesAisubs && <SettingGroup id="subtitles-aisubs" icon={<Sparkles size={18} />} title={t("acct.sub.aisubsTitle")} description={t("acct.sub.aisubsDesc")} actions={<GlassButton type="button" disabled={aisubsCards.length >= AISUBS_MODEL_LIMIT} onClick={addAisubsCard}><Plus size={15} />{t("acct.sub.addFallbackModel")}</GlassButton>}>
          <SettingsToggle label={t("acct.sub.aisubsEnable")} hint={t("acct.form.desc.subtitlesFull")} checked={!!aisubsValue.enabled} onChange={(checked) => updateAisubs("enabled", checked)} />
          <div className="ai-provider-section">
            {aisubsCards.map((card, index) => <div key={card.id} className={`ai-provider-card${dragId === card.id ? " dragging" : ""}${dragOverId === card.id && dragId !== card.id ? " drag-over" : ""}`} draggable={dragId === card.id} onDragStart={(event) => { dragIndexRef.current = index; event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", card.id); }} onDragOver={(event) => { event.preventDefault(); setDragOverId(card.id); const from = dragIndexRef.current; if (from === null || from === index) return; reorderAisubsCard(from, index); dragIndexRef.current = index; }} onDragEnd={() => { setDragId(null); setDragOverId(null); dragIndexRef.current = null; }} onDrop={(event) => event.preventDefault()}>
              <span className="ai-card-handle" title={t("acct.common.dragPriorityTitle")} onPointerDown={() => setDragId(card.id)}><GripVertical size={16} /></span>
              <div className="ai-card-main">
                <div className="ai-card-head"><b>{index === 0 ? t("acct.sub.primaryModel") : t("acct.sub.fallbackModel", { index })}</b><label className="ai-card-enabled"><input type="checkbox" checked={card.enabled !== false} onChange={(event) => updateAisubsCard(index, { enabled: event.target.checked })} />{t("acct.common.enable")}<SettingsHint label={t("acct.common.enable")}>{t("set.help.enabledModel")}</SettingsHint></label>{aisubsCards.length > 1 && <button type="button" className="ai-card-remove" aria-label={t("acct.sub.removeModelAria")} onClick={() => updateAisubsCards(aisubsCards.filter((_, i) => i !== index))}><X size={15} /></button>}</div>
                <div id={index === 0 ? "subtitles-elevenlabs" : undefined} className="settings-anchor-block"><SettingsSelect
                  id={`subtitles-asr-provider-${index}`}
                  label={t("acct.sub.providerLabel")} hint={t("set.help.provider")}
                  ariaLabel={t("acct.sub.providerAria", { index: index + 1 })}
                  value={String(card.provider || "openrouter")}
                  options={Object.entries(AISUBS_PROVIDER_LABELS).map(([key, labelKey]) => ({ value: key, label: t(labelKey), betaAnchor: index === 0 && key !== "openrouter" ? "subtitles-elevenlabs" : undefined }))}
                  onChange={(next) => updateAisubsCardProvider(index, next)}
                /></div>
                <SettingsField label="API Base URL" hint={t("set.help.api")}><input value={card.base_url || ""} placeholder={AISUBS_PROVIDER_DEFAULTS[card.provider] || AISUBS_PROVIDER_DEFAULTS.openrouter} onChange={(event) => updateAisubsCard(index, { base_url: event.target.value })} /></SettingsField>
                <SettingsField label={String(card.provider) === "speechmatics" ? t("acct.sub.speechmaticsModelLabel") : t("acct.sub.modelIdLabel")} hint={String(card.provider) === "vercel" ? t("acct.sub.vercelModelHint") : t("set.help.model")}><input value={card.model || ""} placeholder={AISUBS_PROVIDER_MODELS[card.provider] || ""} onChange={(event) => updateAisubsCard(index, { model: event.target.value })} /></SettingsField>
                <SettingsField label="API Key" hint={t("set.help.key")}><SettingsSecretInput value={card.api_key || ""} placeholder={card.api_key_set ? t("acct.common.keepEmpty") : t("acct.common.enterApiKey")} ariaLabel={t("acct.sub.apiKeyAria", { index: index + 1 })} onChange={(text) => updateAisubsCard(index, { api_key: text })} /></SettingsField>
                {renderAisubsCardResult(card, index)}
              </div>
            </div>)}
          </div>
          <SettingsSelect label={t("acct.sub.trackLanguageLabel")} hint={t("set.help.language")} ariaLabel={t("acct.sub.trackLanguageLabel")} value={aisubsValue.language || "ja"} options={[{ value: "ja", label: t("acct.sub.langJaDefault") }, { value: "ko", label: t("acct.sub.langKo") }, { value: "en", label: t("acct.sub.langEn") }, { value: "zh", label: t("acct.sub.langZh") }, { value: "auto", label: t("acct.sub.langAuto") }]} onChange={(next) => updateAisubs("language", next)} />
          <div className="settings-test-row">
            <GlassButton title={t("acct.sub.testAllTitle")} disabled={testAisubs.isPending} onClick={() => testAisubs.mutate()}><TestTube2 size={17} />{testAisubs.isPending ? (aisubsCards.length > 1 ? t("acct.sub.testingAll") : t("acct.common.testingConnection")) : t("acct.common.testConnection")}</GlassButton>
          </div>
          {testAisubs.isSuccess && (testAisubs.data.ok === false
            ? <div className="form-error">{String(testAisubs.data.message || t("acct.sub.testFailed"))}</div>
            : <div className="success-note">{String(testAisubs.data.message || t("acct.sub.testOk"))}{aisubsTestResults.length > 1 ? t("acct.sub.testElapsedTotal", { ms: testAisubs.data.elapsed_ms || 0 }) : testAisubs.data.elapsed_ms ? t("acct.sub.testElapsed", { ms: testAisubs.data.elapsed_ms }) : ""}</div>)}
          {testAisubs.error && <div className="form-error">{testAisubs.error instanceof Error ? testAisubs.error.message : String(testAisubs.error)}</div>}
          {aisubsUsage.data?.total && <div className="settings-help">{t("acct.sub.usage", { jobs: Number(aisubsUsage.data.total.jobs || 0), minutes: Math.round(Number(aisubsUsage.data.total.audio_seconds || 0) / 60), cost: Number(aisubsUsage.data.total.cost_usd || 0).toFixed(4) })}</div>}
        </SettingGroup>}

        {includesAisubs && <SettingGroup id="subtitles-aisubs-advanced" icon={<Activity size={18} />} title={t("acct.sub.perfTitle")} description={t("acct.sub.perfDesc")}>
          <div className="settings-field-grid">
            <SettingsField label={t("acct.sub.segmentSecondsLabel")} hint={t("acct.sub.segmentHelp")}><input type="number" min="60" max="1800" step="30" value={aisubsValue.segment_seconds ?? 600} onChange={(event) => updateAisubs("segment_seconds", Number(event.target.value) || 600)} /></SettingsField>
            <SettingsField label={t("acct.sub.perUserLimitLabel")} hint={t("set.help.perUser")}><input type="number" min="1" max="20" value={aisubsValue.per_user_active_limit ?? 2} onChange={(event) => updateAisubs("per_user_active_limit", Number(event.target.value) || 2)} /></SettingsField>
            <SettingsField label={t("acct.sub.maxConcurrentLabel")} hint={t("set.help.concurrent")}><input type="number" min="1" max="4" value={aisubsValue.max_concurrent ?? 1} onChange={(event) => updateAisubs("max_concurrent", Number(event.target.value) || 1)} /></SettingsField>
            <SettingsField label={t("acct.sub.requestTimeoutLabel")} hint={t("set.help.timeout")}><input type="number" min="30" max="1800" step="30" value={aisubsValue.request_timeout ?? 420} onChange={(event) => updateAisubs("request_timeout", Number(event.target.value) || 420)} /></SettingsField>
            <SettingsField label={t("acct.sub.maxRetriesLabel")} hint={t("set.help.retries")}><input type="number" min="0" max="6" value={aisubsValue.max_retries ?? 3} onChange={(event) => updateAisubs("max_retries", Number(event.target.value) || 0)} /></SettingsField>
            <SettingsField label={t("acct.sub.translateBatchLabel")} hint={t("set.help.batch")}><input type="number" min="8" max="60" value={aisubsValue.translate_batch_size ?? 28} onChange={(event) => updateAisubs("translate_batch_size", Number(event.target.value) || 28)} /></SettingsField>
          </div>
        </SettingGroup>}

        {includesHardsub && <SettingGroup id="subtitles-hardsub" icon={<ScanText size={18} />} title={t("acct.sub.hardsubTitle")} description={t("acct.sub.hardsubDesc")}>
          <SettingsToggle label={t("acct.sub.hardsubEnable")} hint={t("acct.sub.hardsubHelp")} checked={hardsubValue.enabled !== false} onChange={(checked) => updateHardsub("enabled", checked)} />
          <div className="settings-field-grid">
            <SettingsField label={t("acct.sub.scanStrideLabel")} hint={t("acct.sub.scanStrideHint")}><input type="number" min={6} max={96} value={Number(hardsubValue.scan_stride || 36)} onChange={(event) => updateHardsub("scan_stride", Number(event.target.value))} /></SettingsField>
            <SettingsField label={t("acct.sub.textScoreLabel")} hint={t("acct.sub.textScoreHint")}><input type="number" min={0.3} max={0.95} step={0.05} value={Number(hardsubValue.text_score ?? 0.55)} onChange={(event) => updateHardsub("text_score", Number(event.target.value))} /></SettingsField>
            <SettingsField label={t("acct.sub.minBoxLabel")} hint={t("acct.sub.minBoxHint")}><input type="number" min={6} max={120} value={Number(hardsubValue.min_box_height ?? 14)} onChange={(event) => updateHardsub("min_box_height", Number(event.target.value))} /></SettingsField>
          </div>
          <SettingsSelect label={t("acct.sub.gpuLabel")} hint={t("set.help.gpu")} ariaLabel={t("acct.sub.gpuLabel")} value={String(hardsubValue.use_gpu || "auto")} options={[{ value: "auto", label: t("acct.sub.gpuAuto") }, { value: "off", label: t("acct.sub.gpuOff") }]} onChange={(next) => updateHardsub("use_gpu", next)} />
        </SettingGroup>}

        <SettingsArea anchor="subtitles-acoustic"><AcousticSettingsCard /></SettingsArea>

        <SettingGroup id="subtitles-fonts" icon={<Type size={18} />} title={t("acct.sub.fontsTitle")} description={t("acct.sub.fontsDesc")}>
          {includesAisubs && <>
            <div className="settings-field-grid">
              <FontPicker label={t("acct.sub.aisubsFontLabel")} value={aisubsValue.font_family || ""} fonts={uploadedSubtitleFonts} allowInherit inheritLabel={t("acct.sub.aisubsFontInherit")} onChange={(family) => updateAisubs("font_family", family)} />
            </div>
            <div className="settings-subsection-title"><b>{t("acct.sub.perLanguageFontsTitle")}</b></div>
            <div className="settings-field-grid">
              {AISUBS_FONT_LANGUAGES.map(({ key, label }) => <FontPicker key={key} label={t(label)} allowInherit value={String(aisubsFonts[key] || "")} fonts={uploadedSubtitleFonts} onChange={(family) => updateAisubsFont(key, family)} />)}
            </div>
          </>}
          <FontLibraryPanel />
        </SettingGroup>
      </>}

      {section === "danmaku" && <SettingGroup id="danmaku-service" icon={<MessageSquareText size={18} />} title={t("acct.danmaku.title")}>
        <SettingsToggle label={t("acct.danmaku.enable")} hint={<>{t("acct.danmaku.desc")} {t("acct.danmaku.personalNote")}</>} checked={value.enabled !== false} onChange={(checked) => update("enabled", checked)} />
        <div className="settings-field-grid">
          <SettingsField label="AppId" hint={t("set.help.dandanApp")}><input value={value.app_id || ""} onChange={(event) => update("app_id", event.target.value)} /></SettingsField>
          <SettingsField label={t("acct.danmaku.versionLabel")} hint={t("set.help.dandanVersion")}><input value={value.version || "1.0"} onChange={(event) => update("version", event.target.value)} /></SettingsField>
        </div>
        <SettingsSecretField hint={t("set.help.key")} label={value.app_secret_1_set ? t("acct.danmaku.secret1Configured") : t("acct.danmaku.secret1")} value={String(value.app_secret_1 ?? "")} onChange={(text) => update("app_secret_1", text)} />
        <SettingsSecretField hint={t("set.help.key")} label={value.app_secret_2_set ? t("acct.danmaku.secret2Configured") : t("acct.danmaku.secret2")} value={String(value.app_secret_2 ?? "")} onChange={(text) => update("app_secret_2", text)} />
        <div className="settings-test-row"><GlassButton disabled={testDanmaku.isPending} onClick={() => testDanmaku.mutate()}><TestTube2 size={17} />{testDanmaku.isPending ? t("acct.danmaku.testing") : t("acct.danmaku.test")}</GlassButton></div>
        {testDanmaku.isSuccess && <div className="success-note">{t("acct.danmaku.testOk", { count: testDanmaku.data.count || 0, ms: testDanmaku.data.elapsed_ms || 0 })}</div>}
        {testDanmaku.error && <div className="form-error">{testDanmaku.error instanceof Error ? testDanmaku.error.message : String(testDanmaku.error)}</div>}
      </SettingGroup>}

      {section === "metadata" && <SettingGroup id="metadata-source" icon={<SearchCheck size={18} />} title={t("acct.meta.title")}>
        <SettingsToggle label={t("acct.meta.tmdbEnable")} hint={t("acct.meta.desc")} checked={!!value.tmdb_enabled} onChange={(checked) => update("tmdb_enabled", checked)} />
        <SettingsSecretField hint={t("set.help.key")} label={value.tmdb_bearer_token_set ? t("acct.meta.tokenConfigured") : t("acct.meta.tokenLabel")} value={String(value.tmdb_bearer_token ?? "")} onChange={(text) => update("tmdb_bearer_token", text)} />
        <div className="settings-test-row"><GlassButton disabled={testTmdb.isPending || !value.tmdb_enabled} onClick={() => testTmdb.mutate()}><TestTube2 size={17} />{testTmdb.isPending ? t("acct.meta.savingTesting") : t("acct.meta.saveAndTest")}</GlassButton></div>
        {testTmdb.isSuccess && <div className="success-note">{t("acct.meta.testOk", { ms: testTmdb.data.latency_ms })}</div>}
        {testTmdb.error && <div className="form-error">{testTmdb.error instanceof Error ? testTmdb.error.message : String(testTmdb.error)}</div>}
      </SettingGroup>}

      {section === "services" && <>
        <SettingGroup id="services-qb" icon={<Server size={18} />} title={t("acct.svc.qbTitle")} description={t("acct.svc.qbDesc")}>
          <SettingsField label={t("acct.svc.qbUrlLabel")} hint={t("set.help.qbUrl")}><input value={value.qb_url || value.effective_qb_url || ""} onChange={(event) => update("qb_url", event.target.value)} /></SettingsField>
          <div className="settings-field-grid">
            <SettingsField label={t("acct.svc.qbUsernameLabel")} hint={t("set.help.qbUser")}><input value={value.qb_username || value.effective_qb_username || ""} autoComplete="off" onChange={(event) => update("qb_username", event.target.value)} /></SettingsField>
            <SettingsSecretField hint={t("acct.common.keepEmpty")} label={value.qb_password_set || value.effective_qb_password_set ? t("acct.svc.qbPasswordConfigured") : t("acct.svc.qbPasswordLabel")} value={String(value.qb_password ?? "")} onChange={(text) => update("qb_password", text)} />
          </div>
        </SettingGroup>

        <SettingGroup id="services-downloads" icon={<Download size={18} />} title={t("acct.svc.maintenanceTitle")}>
          <SettingsToggle label={t("acct.svc.backfillToggle")} hint={t("set.help.backfill")} checked={!!value.auto_backfill_enabled} onChange={(checked) => update("auto_backfill_enabled", checked)} />
          <SettingsToggle label={t("acct.svc.postSeedToggle")} hint={t("acct.svc.maintenanceDesc")} checked={value.post_seed_transcode_enabled !== false} onChange={(checked) => update("post_seed_transcode_enabled", checked)} />
          <SettingsField label={t("acct.svc.ratioLabel")} hint={t("set.help.ratio")}><input type="number" min="0.1" max="1000" step="0.1" value={value.post_seed_transcode_ratio ?? 1.2} onChange={(event) => update("post_seed_transcode_ratio", Number(event.target.value))} /></SettingsField>
          {value.post_seed_transcode_status?.status && <div className="success-note">{t("acct.svc.transcodeStatus", { status: String(value.post_seed_transcode_status.status) })}</div>}
        </SettingGroup>
      </>}
      </>}
      {servicesExtras}
      {section === "services" && <>
        {settings.isLoading ? <Skeleton lines={8} /> : <>

        <SettingGroup id="services-smtp" icon={<Mail size={18} />} title={t("acct.svc.smtpTitle")} description={t("acct.svc.smtpDesc")}>
          <SettingsField label={t("acct.svc.smtpHostLabel")} hint={t("set.help.smtpHost")}><input value={value.email_smtp_host || ""} placeholder="smtp.example.com" onChange={(event) => update("email_smtp_host", event.target.value)} /></SettingsField>
          <div className="settings-field-grid">
            <SettingsField label={t("acct.svc.portLabel")} hint={t("set.help.smtpPort")}><input type="number" min="0" max="65535" value={value.email_smtp_port ?? 0} onChange={(event) => update("email_smtp_port", Number(event.target.value) || 0)} /></SettingsField>
            <SettingsSelect label={t("acct.svc.securityLabel")} hint={t("set.help.smtpSecurity")} ariaLabel={t("acct.svc.securityLabel")} value={value.email_smtp_security || "ssl"} options={[{ value: "ssl", label: "SSL", hint: t("acct.svc.sslHint") }, { value: "starttls", label: "STARTTLS", hint: t("acct.svc.starttlsHint") }, { value: "none", label: t("acct.svc.noEncryption"), hint: t("acct.svc.noneHint") }]} onChange={(next) => update("email_smtp_security", next)} />
          </div>
          <div className="settings-field-grid">
            <SettingsField label={t("acct.svc.smtpUsernameLabel")} hint={t("set.help.smtpUser")}><input value={value.email_smtp_username || ""} placeholder="no-reply@example.com" onChange={(event) => update("email_smtp_username", event.target.value)} /></SettingsField>
            <SettingsSecretField hint={t("acct.common.keepEmpty")} label={value.email_smtp_password_set ? t("acct.svc.smtpPasswordConfigured") : t("acct.svc.smtpPasswordLabel")} value={String(value.email_smtp_password ?? "")} onChange={(text) => update("email_smtp_password", text)} />
          </div>
          <SettingsField label={t("acct.svc.fromNameLabel")} hint={t("acct.svc.smtpHelp")}><input value={value.email_from_name || "AniPlayer"} onChange={(event) => update("email_from_name", event.target.value)} /></SettingsField>
        </SettingGroup>

        <SettingGroup id="services-openlist" icon={<Cloud size={18} />} title={t("acct.svc.openlistTitle")} description={t("acct.svc.openlistDesc")}>
          {value.quark_tv_login_status === "ok" && value.quark_openlist_admin_password_set && <div className="success-note" role="status">{t("acct.svc.openlistConnected")}</div>}
          <div className="settings-field-grid">
            <SettingsField label={t("acct.svc.adminUsernameLabel")} hint={t("acct.svc.adminUsernameHint")}><input value={value.quark_openlist_admin_username || "admin"} autoComplete="off" placeholder="admin" onChange={(event) => update("quark_openlist_admin_username", event.target.value)} /></SettingsField>
            <SettingsSecretField hint={t("acct.common.keepEmpty")} label={value.quark_openlist_admin_password_set ? t("acct.svc.adminPasswordConfigured") : t("acct.svc.adminPasswordLabel")} value={String(value.quark_openlist_admin_password ?? "")} onChange={(text) => update("quark_openlist_admin_password", text)} />
          </div>
          <SettingsField label={t("acct.svc.openlistBaseLabel")} hint={t("acct.svc.openlistBaseHint")}><input value={value.quark_openlist_base || "http://127.0.0.1:5244"} placeholder="http://127.0.0.1:5244" onChange={(event) => update("quark_openlist_base", event.target.value)} /></SettingsField>
          <div className="settings-test-row">
            <GlassButton disabled={testOpenlist.isPending} onClick={() => testOpenlist.mutate()}><TestTube2 size={17} />{testOpenlist.isPending ? t("acct.common.testingConnection") : t("acct.common.testConnection")}</GlassButton>
            <GlassButton disabled={repairOpenlist.isPending} onClick={() => repairOpenlist.mutate()}><Wrench size={17} />{repairOpenlist.isPending ? t("acct.svc.repairing") : t("acct.svc.repairMount")}</GlassButton>
          </div>
          {testOpenlist.isSuccess && <div className="success-note">{t("acct.svc.openlistTestOk", { username: String(testOpenlist.data.username), base: String(testOpenlist.data.base), ms: String(testOpenlist.data.elapsed_ms) })}</div>}
          {testOpenlist.error && <div className="form-error">{testOpenlist.error instanceof Error ? testOpenlist.error.message : String(testOpenlist.error)}</div>}
          {repairOpenlist.isSuccess && <div className="success-note">{t("acct.svc.openlistRepairOk", { mount: String(repairOpenlist.data.mount), base: String(repairOpenlist.data.base) })}</div>}
          {repairOpenlist.error && <div className="form-error">{repairOpenlist.error instanceof Error ? repairOpenlist.error.message : String(repairOpenlist.error)}</div>}
          <QuarkLoginCard tokenSet={Boolean(value.quark_tv_refresh_token_set)} />
        </SettingGroup>

        <SettingGroup id="services-pikpak" icon={<HardDrive size={18} />} title={t("acct.pikpak.cardTitle")}>
          <PikPakSettingsCard value={value} update={update} />
        </SettingGroup>

        <SettingGroup id="services-wizard" icon={<Sparkles size={18} />} title={t("acct.svc.wizardTitle")} description={t("acct.svc.wizardDesc")}>
          <div className="settings-test-row"><GlassButton onClick={() => { try { window.localStorage.removeItem("setup-wizard-dismissed"); } catch { /* 忽略 */ } navigate("/account?setup-wizard=1"); }}>{t("acct.svc.wizardRerun")}</GlassButton></div>
        </SettingGroup>
      </>}
      </>}
    </div>
    {!settings.isLoading && save.error && <div className="form-error">{save.error instanceof Error ? save.error.message : String(save.error)}</div>}
    {!settings.isLoading && save.isSuccess && <div className="success-note">{t("acct.form.savedSynced")}</div>}
    {!settings.isLoading && dirty && <div className="settings-save-bar"><span>{t("acct.form.unsavedBar")}</span><GlassButton type="button" className="primary" disabled={save.isPending} onClick={() => { save.reset(); save.mutate(); }}><Save size={16} />{save.isPending ? t("acct.common.savingEllipsis") : t("acct.form.saveChanges")}</GlassButton></div>}
  </section>;
}

function permissionLeaves(node: PermissionTreeNode): string[] {
  if (node.children?.length) return node.children.flatMap(permissionLeaves);
  return node.id ? [node.id] : [];
}

function TreeNode({ node, selected, onLeaf, onGroup }: {
  node: PermissionTreeNode;
  selected: Set<string>;
  onLeaf: (id: string) => void;
  onGroup: (ids: string[], on: boolean) => void;
}) {
  const children = node.children || [];
  if (!children.length) {
    const checked = selected.has(node.id);
    return <label className="perm-leaf"><input type="checkbox" checked={checked} onChange={() => onLeaf(node.id)} /><span><b>{node.label}<SettingsHint label={node.label}>{node.description}</SettingsHint></b></span></label>;
  }
  const leaves = permissionLeaves(node);
  const all = leaves.length > 0 && leaves.every((id) => selected.has(id));
  const some = !all && leaves.some((id) => selected.has(id));
  return <details className="perm-tree-group" open>
    <summary>
      <input
        type="checkbox"
        ref={(el) => { if (el) el.indeterminate = some; }}
        checked={all}
        onChange={() => onGroup(leaves, !all)}
      />
      <b>{node.label}</b>
      <small>{leaves.filter((id) => selected.has(id)).length}/{leaves.length}</small>
    </summary>
    <div className="perm-tree-children">
      {children.map((child) => <TreeNode key={`${node.id}:${child.id}`} node={child} selected={selected} onLeaf={onLeaf} onGroup={onGroup} />)}
    </div>
  </details>;
}

function UsersPanel({ currentUserId }: { currentUserId: string }) {
  const t = useT();
  const queryClient = useQueryClient();
  const users = useQuery({ queryKey: ["users"], queryFn: endpoints.users });
  const guestQuery = useQuery({ queryKey: ["guest-access-settings"], queryFn: endpoints.guestAccess });
  const invitesQuery = useQuery({ queryKey: ["invites"], queryFn: endpoints.listInvites });
  const [username, setUsername] = useState(""); const [password, setPassword] = useState("");
  const [newLimit, setNewLimit] = useState("0");
  const [drafts, setDrafts] = useState<Record<string, string[]>>({});
  const [limitDrafts, setLimitDrafts] = useState<Record<string, string>>({});
  const [deleteTarget, setDeleteTarget] = useState<ManagedUser | null>(null);
  // 权限编辑器按用户折叠：默认收起，点头部展开（避免多用户时页面被权限树撑爆）。
  const [expandedUsers, setExpandedUsers] = useState<Record<string, boolean>>({});
  const create = useMutation({ mutationFn: () => api("/api/users", { method: "POST", body: JSON.stringify({ username, password, permissions: ["monitor.view", "mikan.browse", "agent.use"], daily_traffic_limit_gb: Number(newLimit || 0) }) }), onSuccess: () => { setUsername(""); setPassword(""); setNewLimit("0"); queryClient.invalidateQueries({ queryKey: ["users"] }); } });
  const update = useMutation({ mutationFn: ({ userId, permissions, enabled, dailyLimit }: { userId: string; permissions: string[]; enabled: boolean; dailyLimit: number }) => endpoints.updateUser({ user_id: userId, permissions, enabled, daily_traffic_limit_gb: dailyLimit }), onSuccess: () => queryClient.invalidateQueries({ queryKey: ["users"] }) });
  const guestAccess = useMutation({ mutationFn: (enabled: boolean) => endpoints.setGuestAccess(enabled), onSuccess: (data) => { queryClient.setQueryData(["guest-access-settings"], data); } });
  const remove = useMutation({ mutationFn: (userId: string) => endpoints.deleteUser(userId), onSuccess: (_data, userId) => { setDeleteTarget(null); setDrafts((current) => { const next = { ...current }; delete next[userId]; return next; }); setLimitDrafts((current) => { const next = { ...current }; delete next[userId]; return next; }); queryClient.invalidateQueries({ queryKey: ["users"] }); } });
  const catalog = (users.data?.permissions || []) as PermissionGroup[];
  const selected = (entry: ManagedUser): string[] => drafts[entry.id] ?? entry.permissions ?? [];
  const selectedLimit = (entry: ManagedUser): number => Number(limitDrafts[entry.id] ?? entry.daily_traffic_limit_gb ?? 0);
  const togglePermission = (entry: ManagedUser, permission: string) => setDrafts((current) => { const next = new Set(selected(entry)); if (next.has(permission)) next.delete(permission); else next.add(permission); return { ...current, [entry.id]: [...next] }; });
  return <section className="settings-section"><div className="settings-section-head"><h2>{t("acct.users.title")}<SettingsHint label={t("acct.users.title")}>{t("acct.users.subtitle")}</SettingsHint></h2></div><SettingsPanelTabs /><div className="settings-groups"><SettingsArea anchor="users-guest"><div id="users-guest" className="settings-anchor-block settings-users-block guest-access-card"><div className="settings-section-head"><div><h2>{t("acct.users.guestTitle")}<SettingsHint label={t("acct.users.guestTitle")}>{t("acct.users.guestSubtitle")}</SettingsHint></h2></div></div><SettingsToggle label={t("acct.users.guestToggle")} checked={guestQuery.data?.guest_access === true} disabled={guestQuery.isLoading || guestAccess.isPending} description={t("acct.users.guestToggleDesc")} onChange={(enabled) => guestAccess.mutate(enabled)} />{guestAccess.error && <div className="form-error">{guestAccess.error instanceof Error ? guestAccess.error.message : String(guestAccess.error)}</div>}</div>{invitesQuery.data && <div id="users-invites" className="settings-anchor-block"><InviteCodesCard tree={users.data?.permission_tree || []} defaults={users.data?.default_permissions || []} /></div>}</SettingsArea><SettingsArea anchor="users-list"><section id="users-list" className="settings-anchor-block settings-users-block">
      <form className="create-user" autoComplete="off" onSubmit={(event) => { event.preventDefault(); create.mutate(); }}>
        <SettingsField label={t("acct.users.usernamePlaceholder")} hint={t("set.help.userName")}>
          <input required minLength={3} autoComplete="off" name="new-username" placeholder={t("login.usernameMin")} value={username} onChange={event => setUsername(event.target.value)} />
        </SettingsField>
        <SettingsField label={t("set.nav.password")} hint={t("set.help.userPassword")}>
          <input required minLength={8} type="password" autoComplete="new-password" name="new-password" placeholder={t("login.passwordMin")} value={password} onChange={event => setPassword(event.target.value)} />
        </SettingsField>
        <SettingsField label={t("set.nav.traffic")} hint={t("set.help.traffic")}>
          <input type="number" min="0" step="0.1" placeholder={t("acct.users.trafficPlaceholder")} value={newLimit} onChange={event => setNewLimit(event.target.value)} />
        </SettingsField>
        <GlassButton className="primary"><UserPlus size={17} />{t("acct.users.create")}</GlassButton>
      </form>
      {create.error && <div className="form-error">{create.error instanceof Error ? create.error.message : String(create.error)}</div>}{users.isLoading && <Skeleton lines={5} />}<div className="user-list permission-editor">{(users.data?.users as ManagedUser[] | undefined)?.map((entry) => <article key={entry.id}><header>{entry.role !== "admin" ? <button type="button" className="user-expand-toggle" aria-expanded={Boolean(expandedUsers[entry.id])} title={expandedUsers[entry.id] ? t("acct.users.collapseAria") : t("acct.users.expandAria")} onClick={() => setExpandedUsers((current) => ({ ...current, [entry.id]: !current[entry.id] }))}><span className="profile-avatar small">{String(entry.username).slice(0, 1).toUpperCase()}</span><span className="user-identity"><strong>{entry.username}</strong><small>{entry.enabled ? t("acct.profile.roleUser") : t("acct.users.disabled")}</small></span><ChevronDown size={18} aria-hidden="true" className={`user-expand-chevron${expandedUsers[entry.id] ? " open" : ""}`} /></button> : <><div className="profile-avatar small">{String(entry.username).slice(0, 1).toUpperCase()}</div><div><strong>{entry.username}</strong><p>{t("acct.users.adminAllPerms")}</p></div></>}<div className="user-account-actions"><SettingsToggle label={t("acct.common.enable")} hint={t("set.help.userEnabled")} checked={entry.enabled !== false} onChange={(enabled) => update.mutate({ userId: entry.id, permissions: selected(entry), enabled, dailyLimit: selectedLimit(entry) })} />{entry.id !== currentUserId && <GlassButton className="danger user-delete-button" onClick={() => { remove.reset(); setDeleteTarget(entry); }}><Trash2 size={16} />{t("acct.common.delete")}</GlassButton>}</div></header>{(entry.role === "admin" || expandedUsers[entry.id]) && <AgentBudgetEditor actor={currentUserId} owner={entry.id} />}{entry.role !== "admin" && expandedUsers[entry.id] && <>{(() => {
  const selectedSet = new Set(selected(entry));
  const setBulk = (ids: string[], on: boolean) => setDrafts((current) => {
    const next = new Set(selected(entry));
    ids.forEach((id) => (on ? next.add(id) : next.delete(id)));
    return { ...current, [entry.id]: [...next] };
  });
  const tree = users.data?.permission_tree || [];
  if (!tree.length) {
    return <div className="permission-groups-modern">{catalog.map((group) => <fieldset key={group.id}><legend>{group.label}</legend>{group.permissions.map((permission) => <label key={permission.id}><input type="checkbox" checked={selected(entry).includes(permission.id)} onChange={() => togglePermission(entry, permission.id)} /><span><b>{permission.label}<SettingsHint label={permission.label}>{permission.description}</SettingsHint></b></span></label>)}</fieldset>)}</div>;
  }
  return <div className="perm-tree">{tree.map((domain) => <TreeNode key={domain.id} node={domain} selected={selectedSet} onLeaf={(id) => setBulk([id], !selectedSet.has(id))} onGroup={setBulk} />)}</div>;
})()}<label className="traffic-limit-field"><span><b>{t("acct.users.trafficLimitLabel")}<SettingsHint label={t("acct.users.trafficLimitLabel")}>{t("set.help.traffic")}</SettingsHint></b><small>{t("set.nav.usage", { used: ((entry.daily_traffic_used_bytes || 0) / 1024 ** 3).toFixed(2) })}</small></span><input type="number" min="0" max="100000" step="0.1" value={limitDrafts[entry.id] ?? String(entry.daily_traffic_limit_gb || 0)} onChange={(event) => setLimitDrafts((current) => ({ ...current, [entry.id]: event.target.value }))} /><em>{t("acct.users.gbPerDay")}</em></label><GlassButton className="primary user-permission-save" disabled={update.isPending} onClick={() => update.mutate({ userId: entry.id, permissions: selected(entry), enabled: entry.enabled !== false, dailyLimit: selectedLimit(entry) })}><Save size={16} />{t("acct.users.savePerms")}</GlassButton></>}</article>)}</div>{update.error && <div className="form-error">{update.error instanceof Error ? update.error.message : String(update.error)}</div>}</section></SettingsArea></div>{deleteTarget && <Modal title={t("acct.users.deleteTitle")} onClose={() => setDeleteTarget(null)} closeDisabled={remove.isPending}><div className="delete-user-confirm"><p>{t("acct.users.deleteConfirmPre")}<strong>{deleteTarget.username}</strong>{t("acct.users.deleteConfirmPost")}</p><small>{t("acct.users.deleteNote")}</small>{remove.error && <div className="form-error">{remove.error instanceof Error ? remove.error.message : String(remove.error)}</div>}<div className="sheet-actions"><GlassButton disabled={remove.isPending} onClick={() => setDeleteTarget(null)}>{t("acct.common.cancel")}</GlassButton><GlassButton className="danger" disabled={remove.isPending} onClick={() => remove.mutate(deleteTarget.id)}><Trash2 size={16} />{remove.isPending ? t("acct.users.deleting") : t("acct.users.deleteConfirm")}</GlassButton></div></div></Modal>}</section>;
}


/** 邀请码管理: 管理员创建携带默认权限的邀请码, 配合邮箱验证码完成自助注册。 */
/** 有效期展示: 后端存秒级时间戳, 0/空 = 永久有效。
 * 修复点: 直接 new Date(秒) 会被当毫秒解析成 1970 年。 */
export function inviteExpiryText(invite: Pick<InviteRecord, "expires_at" | "expired" | "disabled">): string {
  if (invite.disabled) return tNow("acct.invite.statusDisabled");
  if (invite.expired) return tNow("acct.invite.statusExpired");
  if (!invite.expires_at) return tNow("acct.invite.statusPermanent");
  return tNow("acct.invite.expiresOn", { date: new Date(invite.expires_at * 1000).toLocaleDateString() });
}

function InviteCodesCard({ tree, defaults }: { tree: PermissionTreeNode[]; defaults: string[] }) {
  const t = useT();
  const queryClient = useQueryClient();
  const invites = useQuery({ queryKey: ["invites"], queryFn: endpoints.listInvites });
  const leaves = useMemo(() => {
    const out: Array<{ id: string; label: string }> = [];
    const walk = (nodes: PermissionTreeNode[]) => {
      for (const node of nodes) {
        if (node.children?.length) walk(node.children);
        else out.push({ id: node.id, label: node.label || node.id });
      }
    };
    walk(tree || []);
    return out;
  }, [tree]);
  const [selected, setSelected] = useState<string[]>([]);
  // 权限树经 users 查询异步到达，晚于本组件首次渲染：此前 useState 初始化器
  // 只跑一次，树晚到时 selected 已定格为空——页面全灰、生成的邀请码不带权限。
  // 树首次就绪后按 defaults（缺省全选）播种一次，之后尊重用户改动。
  const seededRef = useRef(false);
  useEffect(() => {
    if (seededRef.current || leaves.length === 0) return;
    seededRef.current = true;
    setSelected(defaults.length ? defaults : leaves.map((leaf) => leaf.id));
  }, [defaults, leaves]);
  const [limit, setLimit] = useState("0");
  const [maxUses, setMaxUses] = useState("1");
  const [expiresDays, setExpiresDays] = useState("7");
  const [inviteName, setInviteName] = useState("");
  const [customCode, setCustomCode] = useState("");
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const [detail, setDetail] = useState<InviteRecord | null>(null);
  const [error, setError] = useState("");
  const create = useMutation({
    mutationFn: () => {
      const payload: Parameters<typeof endpoints.createInvite>[0] = {
        permissions: selected, daily_traffic_limit_gb: Number(limit) || 0,
        max_uses: Number(maxUses) || 0, expires_days: Number(expiresDays) || 0,
      };
      if (inviteName.trim()) payload.name = inviteName.trim();
      if (customCode.trim()) payload.code = customCode.trim().toUpperCase();
      return endpoints.createInvite(payload);
    },
    onSuccess: () => {
      setInviteName(""); setCustomCode("");
      void queryClient.invalidateQueries({ queryKey: ["invites"] });
    },
    onError: (reason) => setError(reason instanceof Error ? reason.message : String(reason)),
  });
  const remove = useMutation({
    mutationFn: (id: number) => endpoints.deleteInvite(id),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["invites"] }),
    onError: (reason) => setError(reason instanceof Error ? reason.message : String(reason)),
  });
  const copyCode = async (invite: InviteRecord) => {
    try {
      await navigator.clipboard.writeText(invite.code);
      setCopiedId(invite.id);
      window.setTimeout(() => setCopiedId((current) => current === invite.id ? null : current), 1600);
    } catch { /* 忽略: 剪贴板不可用时不打断 */ }
  };
  const submit = () => {
    setError("");
    // 负数在前端给出可读的行内错误, 不再等后端 422。
    const negative = ([["acct.invite.trafficDt", Number(limit)], ["acct.invite.usesLabel", Number(maxUses)], ["acct.invite.expiryDt", Number(expiresDays)]] as const)
      .find(([, value]) => value < 0);
    if (negative) { setError(tNow("acct.invite.negativeValue", { field: tNow(negative[0]) })); return; }
    if (Number(expiresDays) > 9999) { setError(tNow("acct.invite.expiryMax")); return; }
    create.mutate();
  };
  const leafLabel = (id: string) => leaves.find((leaf) => leaf.id === id)?.label || id;

  return <div className="invite-card">
    <div className="settings-section-head"><div><h3>{t("acct.invite.title")}<SettingsHint label={t("acct.invite.title")}>{t("acct.invite.subtitle")}</SettingsHint></h3></div></div>
    {leaves.length > 0 && (
      <div className="invite-permissions-block">
        <div className="invite-permissions-head">
          <b>{t("acct.invite.carryPerms")}</b>
          <small>{t("acct.invite.selectedCount", { count: selected.length, total: leaves.length })}</small>
          <span className="invite-permissions-actions">
            <button type="button" onClick={() => setSelected(leaves.map((leaf) => leaf.id))}>{t("acct.invite.selectAll")}</button>
            <button type="button" onClick={() => setSelected([])}>{t("acct.invite.clearAll")}</button>
          </span>
        </div>
        <div className="invite-permissions">{leaves.map((leaf) => {
          const on = selected.includes(leaf.id);
          return (
            <button key={leaf.id} type="button" className={`invite-permission-pill${on ? " on" : ""}`} title={leaf.id} aria-pressed={on}
              onClick={() => setSelected((current) => current.includes(leaf.id) ? current.filter((id) => id !== leaf.id) : [...current, leaf.id])}>
              {on && <Check size={11} />}{leaf.label}
            </button>
          );
        })}</div>
      </div>
    )}
    <div className="invite-create-row">
      <SettingsField label={t("acct.invite.nameLabel")} hint={t("acct.invite.namePlaceholder")}><input value={inviteName} maxLength={40} placeholder={t("acct.invite.namePlaceholder")} onChange={(event) => setInviteName(event.target.value)} /></SettingsField>
      <SettingsField label={t("acct.invite.customCodeLabel")} hint={t("acct.invite.customCodePlaceholder")}><input value={customCode} placeholder={t("acct.invite.customCodePlaceholder")} onChange={(event) => setCustomCode(event.target.value.toUpperCase().replace(/[^A-Z0-9-]/g, ""))} /></SettingsField>
      <SettingsField label={t("acct.invite.trafficLabel")} hint={t("acct.invite.trafficHint")}><input type="number" min="0" step="0.5" value={limit} onChange={(event) => setLimit(event.target.value)} /></SettingsField>
      <SettingsField label={t("acct.invite.usesLabel")} hint={t("acct.invite.usesHint")}><input type="number" min="0" max="1000" value={maxUses} onChange={(event) => setMaxUses(event.target.value)} /></SettingsField>
      <SettingsField label={t("acct.invite.expiryLabel")} hint={t("acct.invite.expiryHint")}><input type="number" min="0" max="9999" value={expiresDays} onChange={(event) => setExpiresDays(event.target.value)} /></SettingsField>
      <GlassButton className="primary" disabled={create.isPending} onClick={submit}><Plus size={16} />{t("acct.invite.generate")}</GlassButton>
    </div>
    {error && <div className="form-error">{error}</div>}
    {remove.error && <div className="form-error">{remove.error instanceof Error ? remove.error.message : String(remove.error)}</div>}
    <div className="invite-list">
      {(invites.data?.invites || []).map((invite) => (
        <article key={invite.id} className={invite.disabled || invite.expired ? "dead" : ""}>
          <button type="button" className="invite-code" title={t("acct.invite.copyTitle")} onClick={() => { void copyCode(invite); }}>
            <code>{invite.code}</code>
            {copiedId === invite.id && <i className="invite-copied"><Check size={11} />{t("acct.invite.copied")}</i>}
          </button>
          {invite.name && <span className="invite-name">{invite.name}</span>}
          <span>{t("acct.profile.permCount", { count: invite.permissions.length })}</span>
          <span>{t("acct.invite.usedCount", { used: invite.used_count, max: invite.max_uses === 0 ? "∞" : invite.max_uses })}</span>
          <span>{inviteExpiryText(invite)}</span>
          <GlassButton onClick={() => setDetail(invite)}><Eye size={15} />{t("acct.invite.detail")}</GlassButton>
          <GlassButton className="danger" onClick={() => remove.mutate(invite.id)}><Trash2 size={15} /></GlassButton>
        </article>
      ))}
      {(invites.data?.invites || []).length === 0 && <p className="invite-empty">{t("acct.invite.empty")}</p>}
    </div>
    {detail && <Modal title={t("acct.invite.detailTitle") + (detail.name ? t("acct.invite.detailTitleSuffix", { name: detail.name }) : "")} onClose={() => setDetail(null)}>
      <div className="invite-detail">
        <div className="invite-detail-code"><code>{detail.code}</code><GlassButton onClick={() => { void copyCode(detail); }}>{copiedId === detail.id ? <><Check size={15} />{t("acct.invite.copied")}</> : <><Copy size={15} />{t("acct.invite.copy")}</>}</GlassButton></div>
        <dl className="invite-detail-list">
          <dt>{t("acct.invite.nameDt")}</dt><dd>{detail.name || "—"}</dd>
          <dt>{t("acct.invite.carryPerms")}</dt><dd>{detail.permissions.length ? detail.permissions.map(leafLabel).join("、") : "—"}</dd>
          <dt>{t("acct.invite.trafficDt")}</dt><dd>{detail.daily_traffic_limit_gb > 0 ? `${detail.daily_traffic_limit_gb} GB` : t("acct.invite.unlimited")}</dd>
          <dt>{t("acct.invite.usesDt")}</dt><dd>{t("acct.invite.usedCount", { used: detail.used_count, max: detail.max_uses === 0 ? "∞" : detail.max_uses })}</dd>
          <dt>{t("acct.invite.expiryDt")}</dt><dd>{inviteExpiryText(detail)}</dd>
          <dt>{t("acct.invite.createdDt")}</dt><dd>{detail.created_at ? new Date(detail.created_at * 1000).toLocaleString() : "—"}</dd>
          <dt>{t("acct.invite.creatorDt")}</dt><dd>{detail.created_by || "—"}</dd>
        </dl>
      </div>
    </Modal>}
  </div>;
}

function Diagnostics() {
  const t = useT();
  const diagnostics = useQuery({ queryKey: ["diagnostics"], queryFn: () => api<Record<string, any>>("/api/v1/diagnostics") });
  const audit = useQuery({ queryKey: ["audit"], queryFn: () => endpoints.auditEvents(60), staleTime: 10_000 });
  const events = audit.data?.events || [];
  return <section className="settings-section">
    <div className="settings-section-head"><div><h2>{t("account.tab.diagnostics")}</h2></div><GlassButton onClick={() => { void diagnostics.refetch(); void audit.refetch(); }}><Database size={17} />{t("acct.diag.recheck")}</GlassButton></div>
    <div className="settings-groups">
      <SettingGroup id="diagnostics-run" icon={<Activity size={18} />} title={t("acct.diag.title")} description={t("acct.diag.runDesc")}>
        {diagnostics.isLoading ? <Skeleton lines={6} /> : <dl className="diagnostic-list">{Object.entries(diagnostics.data || {}).filter(([key]) => key !== "ok").map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{String(value ?? "-")}</dd></div>)}</dl>}
      </SettingGroup>
      <SettingGroup id="diagnostics-audit" icon={<Database size={18} />} title={t("acct.diag.auditTitle")} description={t("acct.diag.auditDesc")}>
        {audit.isLoading && <Skeleton lines={4} />}
        {audit.error && <div className="form-error">{audit.error instanceof Error ? audit.error.message : String(audit.error)}</div>}
        {!audit.isLoading && !audit.error && events.length === 0 && <p className="settings-help">{t("acct.diag.auditEmpty")}</p>}
        {events.length > 0 && <div className="audit-list">{events.map((event) => <article key={event.id}>
          <span className="audit-action">{event.action}</span>
          <span className="audit-resource" title={event.resource || ""}>{event.resource || "-"}</span>
          <span className="audit-actor">{event.actor_id || "-"}</span>
          <time>{event.created_at ? new Date(event.created_at).toLocaleString() : "-"}</time>
        </article>)}</div>}
      </SettingGroup>
    </div>
  </section>;
}
