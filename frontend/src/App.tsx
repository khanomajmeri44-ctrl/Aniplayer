import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CloudOff, RotateCw } from "lucide-react";
import { Navigate, Route, Routes, useLocation, useSearchParams } from "react-router-dom";
import Shell from "./components/Shell";
import ApkPrompt from "./components/ApkPrompt";
import { GlassButton, Skeleton } from "./components/Ui";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ApiError, endpoints, UNAUTHORIZED_EVENT, isNetworkError } from "./lib/api";
import { clearCatalogCache } from "./lib/catalogCache";
import { catalogQueryKey } from "./lib/catalogQuery";
import { clearDiscoveryCache } from "./lib/discoverQuery";
import { jobsPollingInterval, jobsQueryOptions } from "./lib/jobsQuery";
import { clearLocalCache } from "./lib/localCache";
import { usePreferencePatches } from "./lib/preferencePatch";
import { bumpSessionEpoch } from "./lib/sessionEpoch";
import { scheduleIdlePrefetch, shouldPrefetchIdleRoutes, type ConnectionHint } from "./lib/prefetch";
import LoginPage from "./pages/LoginPage";
import type { AuthState, Preferences } from "./types";
import { QrApprovePage } from "./components/QrLogin";
import { logoKeyOf, themeStore } from "./lib/theme";
import { listenForWatchNavigation } from "./lib/playerNavigation";
import { BUILT_IN_FONT_IDS, applyUiFontDocument } from "./lib/uiFonts";
import { i18nStore, isUiLocale, useT } from "./i18n";
import { AppMessages } from "./components/AppMessages";

// 浏览器前进/后退标记: 回退时保留原滚动位置, 新导航才回到页首。
let navigatedByPop = false;
if (typeof window !== "undefined") {
  window.addEventListener("popstate", () => { navigatedByPop = true; });
}

const AgentPage = lazy(() => import("./pages/AgentPage"));
const AccountPage = lazy(() => import("./pages/AccountPage"));
const DetailPage = lazy(() => import("./pages/DetailPage"));
const DiscoverPage = lazy(() => import("./pages/DiscoverPage"));
const LibraryPage = lazy(() => import("./pages/LibraryPage"));
const PersonPage = lazy(() => import("./pages/PersonPage"));
const SetupWizard = lazy(() => import("./pages/SetupWizard"));
const TasksPage = lazy(() => import("./pages/TasksPage"));
const VaGraphPage = lazy(() => import("./pages/vaGraph/VaGraphPage"));
const WatchPage = lazy(() => import("./pages/WatchPage"));

export default function App() {
  useEffect(listenForWatchNavigation, []);
  useEffect(() => {
    const openNavigationTarget = (event: MouseEvent) => {
      if (event.button !== 1 || !(event.target instanceof Element)) return;
      const control = event.target.closest<HTMLElement>("[data-middle-href]");
      const href = control?.dataset.middleHref;
      if (!control || !href || control.matches(":disabled") || control.getAttribute("aria-disabled") === "true") return;
      event.preventDefault();
      window.open(new URL(href, window.location.href).href, "_blank", "noopener,noreferrer");
    };
    document.addEventListener("auxclick", openNavigationTarget);
    return () => document.removeEventListener("auxclick", openNavigationTarget);
  }, []);
  const queryClient = useQueryClient();
  const { pathname } = useLocation();
  const auth = useQuery({ queryKey: ["auth"], retry: false, queryFn: async () => {
    try { return await endpoints.auth(); }
    catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        // Revoke the cached identity before publishing the rejection. A later
        // failed retry must not revive it as an allegedly valid stale result.
        queryClient.setQueryData<AuthState>(["auth"], previous => previous
          ? { ...previous, authenticated: false, user: null } : previous);
      }
      throw error;
    }
  } });
  const themeUserId = auth.data?.user?.id;
  const signedIn = Boolean(auth.data?.authenticated && auth.data.user);
  // Any non-auth 401 means the browser session expired. Publish the local
  // signed-out state immediately instead of leaving each page's error card up.
  useEffect(() => {
    const expire = () => {
      // 会话过期 = 登录会话代次推进：排队中的偏好 PATCH（含语言）随之作废。
      bumpSessionEpoch();
      queryClient.setQueryData<AuthState>(["auth"], (previous) => previous
        ? { ...previous, authenticated: false, user: null, email: undefined }
        : previous);
    };
    window.addEventListener(UNAUTHORIZED_EVENT, expire);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, expire);
  }, [queryClient]);
  const pageRef = useRef<HTMLDivElement>(null);
  // 路由切换过渡: 轻量 WAAPI 淡入+上移(仅 transform/opacity, 合成器驱动),
  // 尊重 prefers-reduced-motion; 播放页同样适用且不阻塞播放器启动。
  useEffect(() => {
    const el = pageRef.current;
    if (!el || typeof el.animate !== "function") return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    el.animate(
      [{ opacity: 0, transform: "translateY(10px)" }, { opacity: 1, transform: "none" }],
      { duration: 240, easing: "cubic-bezier(.2,.8,.2,1)" },
    );
  }, [pathname]);
  // 新导航回到页首; 浏览器前进/后退由 history.scrollRestoration 保留位置。
  useEffect(() => {
    if (!navigatedByPop) window.scrollTo(0, 0);
    navigatedByPop = false;
  }, [pathname]);
  useEffect(() => {
    // Playback owns the bandwidth while this route is active.
    if (!signedIn || /^\/watch\/*$/i.test(pathname)) return;
    // 下载片库与所选语言并行。未登录时保留带宽给登录、注册和扫码。
    void import("./pages/LibraryPage").catch(() => undefined);
    const connection = (navigator as { connection?: ConnectionHint }).connection;
    if (!shouldPrefetchIdleRoutes(connection)) return undefined;
    // 其余路由等片库数据落定、再缓冲片刻后预热：慢网上提前下载会与首屏关键数据抢带宽。
    let warmed = false;
    let cancelIdle: (() => void) | undefined;
    let timer = 0;
    const startWarm = () => {
      if (warmed) return;
      warmed = true;
      cancelIdle = scheduleIdlePrefetch(() => {
        // Individual failures are handled by the requested route. Speculative
        // requests must not become unhandled rejections on an unstable link.
        void Promise.allSettled([
          import("./pages/DetailPage"),
          import("./pages/DiscoverPage"),
          import("./pages/TasksPage"),
          import("./pages/AccountPage"),
          import("./pages/AgentPage"),
          import("./pages/vaGraph/VaGraphPage"),
          import("./pages/WatchPage"),
        ]);
      });
    };
    const scheduleWarm = () => { timer = window.setTimeout(startWarm, 1200); };
    const cached = themeUserId ? queryClient.getQueryState(catalogQueryKey(themeUserId)) : undefined;
    const unsubscribe = queryClient.getQueryCache().subscribe((event) => {
      if (event.query.queryKey[0] === "catalog" && event.query.queryKey[1] === themeUserId && event.query.state.status !== "pending" && event.query.state.fetchStatus === "idle") {
        unsubscribe();
        scheduleWarm();
      }
    });
    if (cached && cached.status !== "pending" && cached.fetchStatus === "idle") {
      unsubscribe();
      scheduleWarm();
    }
    return () => { unsubscribe(); window.clearTimeout(timer); cancelIdle?.(); };
  }, [queryClient, pathname, themeUserId, signedIn]);
  // 主题系统：液态玻璃与调色板已在 main.tsx 渲染前经设备快照恢复（启动屏跟随主题），
  // 这里只在认证解析后载入该账号的持久化主题做精确校正。
  // 必须位于任何早退 return 之前（hooks 顺序约束）。
  useEffect(() => { if (themeUserId) themeStore.load(themeUserId); }, [themeUserId]);
  const preferences = useQuery({ queryKey: ["preferences"], queryFn: endpoints.preferences, enabled: !!auth.data?.authenticated && auth.data.user?.role !== "guest" });
  const jobs = useQuery({
    ...jobsQueryOptions(themeUserId || "", queryClient),
    enabled: !!auth.data?.authenticated && auth.data.user?.role !== "guest",
    // Tasks owns its live stream and polling fallback while it is mounted.
    refetchInterval: (query) => pathname === "/tasks" ? false : jobsPollingInterval(query.state.data?.jobs),
  });
  // 偏好保存（B1 全栈 i18n 防线）：会话代次 + expected_user_id 服务端比对 +
  // 序号守卫 + 确认值回退（lib/preferencePatch.ts，七断言测试在案）。
  // auth 用户 id 变化时重新构建（scope 串行键随之切换）。
  const t = useT();
  const { updatePrefs: patchPrefsGuarded, applyServerLanguage } = usePreferencePatches(themeUserId);
  const serverLanguage = preferences.data?.preferences?.ui_language;
  useEffect(() => { applyServerLanguage(serverLanguage); }, [applyServerLanguage, serverLanguage]);
  // 首装向导门控: 管理员 + 基础配置(媒体目录/qB)未就绪 + 本浏览器未关闭过。
  // 「稍后再说」落 localStorage 一次即不再自动弹出; ?setup-wizard 强制重开。
  const [searchParams, setSearchParams] = useSearchParams();
  const wizardStatus = useQuery({ queryKey: ["setup-status"], queryFn: endpoints.setupStatus, enabled: Boolean(auth.data?.user?.is_admin), retry: false, staleTime: 10_000 });
  const [wizardDismissed, setWizardDismissed] = useState(() => {
    try { return window.localStorage.getItem("setup-wizard-dismissed") === "1"; } catch { return true; }
  });
  const wizardForced = searchParams.has("setup-wizard");
  // 闩锁: 向导弹出后, 中途的状态刷新(比如保存了 qB 地址让 done 翻真)
  // 不得把它从用户手里关掉; 只有主动关闭才落闩。
  const [wizardLatched, setWizardLatched] = useState(false);
  const wizardShouldOpen = Boolean(auth.data?.user?.is_admin)
    && wizardStatus.data?.ok === true
    && wizardStatus.data.done === false;
  useEffect(() => {
    if (wizardShouldOpen) setWizardLatched(true);
  }, [wizardShouldOpen]);
  const wizardOpen = Boolean(auth.data?.user?.is_admin)
    && (!wizardDismissed || wizardForced)
    && (wizardLatched || wizardShouldOpen || wizardForced);
  const closeWizard = () => {
    try { window.localStorage.setItem("setup-wizard-dismissed", "1"); } catch { /* 隐私模式等场景忽略 */ }
    setWizardDismissed(true);
    setWizardLatched(false);
    if (wizardForced) {
      searchParams.delete("setup-wizard");
      setSearchParams(searchParams, { replace: true });
    }
    void queryClient.invalidateQueries({ queryKey: ["setup-status"] });
  };
  // 界面字号: 根级 zoom 变量; 播放页强制 100%(播放器布局是 JS 测量, 缩放会干扰手势/字幕定位)。
  const uiFontScale = (preferences.data?.preferences || {}).ui_font_scale;
  useEffect(() => {
    const scale = pathname === "/watch" ? 1 : (typeof uiFontScale === "number" && uiFontScale >= 0.85 && uiFontScale <= 1.3 ? uiFontScale : 1);
    document.documentElement.style.setProperty("--app-font-zoom", String(scale));
  }, [uiFontScale, pathname]);
  // 界面字体: 内建字体直接应用; 自定义上传字体先取列表再应用(取失败仍按内建回落)。
  const uiFontId = (preferences.data?.preferences || {}).ui_font;
  useEffect(() => {
    if (!uiFontId || BUILT_IN_FONT_IDS.has(uiFontId)) {
      applyUiFontDocument(uiFontId);
      return;
    }
    let cancelled = false;
    endpoints.uiFonts()
      .then((data) => { if (!cancelled) applyUiFontDocument(uiFontId, data.fonts); })
      .catch(() => { if (!cancelled) applyUiFontDocument(undefined); });
    return () => { cancelled = true; };
  }, [uiFontId]);

  if (auth.isLoading) {
    // 主题对应 logo 变体（小寻定制主题按主色取最近变体，与顶栏/favicon 同语义）。
    // 快照已在 main.tsx 首帧前恢复，启动屏首渲染即命中正确主题。
    const logoKey = logoKeyOf(themeStore.snapshot);
    const bootLogoSrc = logoKey ? `/static/logo/logo-${logoKey}.png` : "/static/app-icon-192.png";
    return (
      <div className="boot-screen" role="status" aria-label={t("app.boot.loading")}>
        <img className="boot-logo" src={bootLogoSrc} alt="" onError={(event) => { if (!event.currentTarget.src.endsWith("/static/app-icon-192.png")) event.currentTarget.src = "/static/app-icon-192.png"; }} />
        <span className="boot-dots" aria-hidden="true"><i /><i /><i /></span>
        <span className="boot-brand">AniPlayer</span>
      </div>
    );
  }
  // A failed background refresh retains the last authenticated result. Keep
  // its mounted player on transport/5xx failures; a rejected or expired session
  // must still close it. Initial failures never gain authenticated content.
  const transientAuthFailure = isNetworkError(auth.error)
    || (auth.error instanceof ApiError && auth.error.status >= 500 && auth.error.status < 600);
  const keepAuthenticatedPage = auth.data?.authenticated && auth.data.user && transientAuthFailure;
  if (auth.error && !keepAuthenticatedPage) {
    // 网络类失败(TypeError: Failed to fetch 等)给本地化说明，原始浏览器文案
    // 降级为小字技术细节。此时服务器不可达：界面只允许内联 SVG 图标，不得
    // 依赖任何 /static 资源(图片会裂)。
    const networkLike = isNetworkError(auth.error);
    const rawMessage = auth.error instanceof Error ? auth.error.message : String(auth.error);
    return (
      <div className="boot-error" role="alert">
        <div className="boot-error-card">
          <span className="boot-error-icon" aria-hidden="true"><CloudOff size={26} /></span>
          <h1>{t("app.boot.unavailable")}</h1>
          <p>{networkLike ? t("app.boot.networkError") : rawMessage}</p>
          {networkLike && <code>{rawMessage}</code>}
          <GlassButton className="primary" disabled={auth.isFetching} onClick={() => auth.refetch()}>
            <RotateCw size={17} className={auth.isFetching ? "spin" : ""} />{auth.isFetching ? t("app.boot.retrying") : t("app.boot.retry")}
          </GlassButton>
        </div>
      </div>
    );
  }
  // 登录/扫码/注册/访客登录均为会话切换：推进会话代次，作废排队中的旧偏好 PATCH。
  if (!auth.data?.authenticated || !auth.data.user) return <LoginPage state={auth.data!} onSubmit={async (username, password, setup) => { await endpoints.login(username, password, setup); bumpSessionEpoch(); await auth.refetch(); }} onQrAuthenticated={async () => { bumpSessionEpoch(); await auth.refetch(); }} onRegistered={async () => { bumpSessionEpoch(); await auth.refetch(); }} onGuestLogin={async () => { await endpoints.guestLogin(); bumpSessionEpoch(); await auth.refetch(); }} />;
  const user = auth.data.user;
  const isGuest = user.role === "guest";
  const prefs: Preferences = preferences.data?.preferences || {};
  const activeJobs = (jobs.data?.jobs || []).filter((job) => ["queued", "running", "canceling", "waiting_input"].includes(job.status)).length;
  const logout = async () => {
    // 注销开始即推进会话代次：排队/在途的偏好 PATCH 全部作废或变为 no-op。
    bumpSessionEpoch();
    try {
      await endpoints.logout();
    } catch {
      // 会话可能已过期或网络中断：服务端会话可能仍在，但本机仍应立即
      // 清除账号数据并回到登录页，下一次加载再由服务端状态校准。
    }
    clearCatalogCache(user.id);
    clearLocalCache("watch-progress", user.id);
    clearDiscoveryCache(user.id);
    // 保留 auth 查询本身，登录页需要 initialized 才能正确渲染。
    queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== "auth" });
    queryClient.setQueryData<AuthState>(["auth"], (previous) => previous
      ? { ...previous, authenticated: false, user: null }
      : { ok: true, initialized: true, authenticated: false, user: null });
  };
  const updatePrefs = (patch: Partial<Preferences>) => {
    queryClient.setQueryData(["preferences"], { ok: true, preferences: { ...prefs, ...patch } });
    if (isGuest) {
      if ("ui_language" in patch && isUiLocale(patch.ui_language)) i18nStore.setLocale(patch.ui_language);
      return;
    }
    patchPrefsGuarded(patch);
  };
  return <AppMessages><Shell user={user} activeJobs={activeJobs} onLogout={logout}>{!isGuest && <ApkPrompt authenticated={true} />}{wizardOpen && <div className="setup-overlay"><Suspense fallback={null}><SetupWizard onClose={closeWizard} /></Suspense></div>}<div className="page-fade" ref={pageRef}><ErrorBoundary><Suspense fallback={<div className="route-loading"><Skeleton lines={5} /></div>}><Routes><Route path="/" element={<Navigate to="/library" replace />} /><Route path="/library" element={<LibraryPage userId={user.id} preferences={prefs} onPreferences={updatePrefs} readOnly={isGuest} />} /><Route path="/library/:id" element={<DetailPage user={user} preferences={prefs} onPreferences={updatePrefs} />} /><Route path="/people/:id" element={isGuest ? <Navigate to="/library" replace /> : <PersonPage />} /><Route path="/va-graph" element={isGuest ? <Navigate to="/library" replace /> : <VaGraphPage key={user.id} />} /><Route path="/discover" element={isGuest ? <Navigate to="/library" replace /> : <DiscoverPage key={user.id} userId={user.id} preferences={prefs} preferencesReady={preferences.data !== undefined} onPreferences={updatePrefs} canManualRss={user.is_admin || user.permissions.includes("subscription.rss")} />} /><Route path="/agent" element={isGuest ? <Navigate to="/library" replace /> : <AgentPage user={user} onPreferences={updatePrefs} />} /><Route path="/tasks" element={isGuest ? <Navigate to="/library" replace /> : <TasksPage key={user.id} userId={user.id} canViewRescue={user.is_admin || user.permissions.includes("monitor.view")} manageSettings={user.is_admin || user.permissions.includes("settings.manage")} />} /><Route path="/account" element={isGuest ? <Navigate to="/library" replace /> : <AccountPage user={user} preferences={prefs} onPreferences={updatePrefs} onLogout={logout} />} /><Route path="/qr-login" element={isGuest ? <Navigate to="/library" replace /> : <QrApprovePage />} /><Route path="/settings" element={<Navigate to={isGuest ? "/library" : "/account"} replace />} /><Route path="/users" element={<Navigate to={isGuest ? "/library" : "/account"} replace />} /><Route path="/watch" element={<WatchPage user={user} preferences={prefs} onPreferences={updatePrefs} />} /><Route path="*" element={<Navigate to="/library" replace />} /></Routes></Suspense></ErrorBoundary></div></Shell></AppMessages>;
}
