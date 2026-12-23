import { episodeDisplayLabel, episodeDisplayNumber } from "../lib/episodeNumber";
import { episodeName, installmentLabel as installmentLabelOf } from "../lib/catalogText";
import { tNow, useT } from "../i18n";
import { observeTranscodeProgress } from "./watch/transcodeProgress";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Captions,
  Check,
  Gauge,
  Maximize,
  Minimize,
  Pause,
  Play,
  SkipForward,
  Users,
  Volume2,
  VolumeX,
  MonitorUp,
} from "lucide-react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { endpoints } from "../lib/api";
import { libraryHref } from "../lib/libraryNavigation";
import { WatchMetadata, WatchSidebar } from "./watch/WatchPageDetails";
import { WatchRoomDialog } from "./watch/WatchRoomDialog";
import { watchPlaybackHref } from "../lib/watchPlaybackHref";
const BgmComments = lazy(() => import("../components/BgmComments").then((module) => ({ default: module.BgmComments })));
import { BgmRateDialog } from "../components/BgmRateDialog";
import { IconButton, Modal } from "../components/Ui";
import DanmakuLayer from "../components/DanmakuLayer";
import PlayerTimelineControl from "../components/PlayerTimelineControl";
import PlayerCenterPlay from "../components/PlayerCenterPlay";
import WatchEpisodeEnd, { useWatchEpisodeEnd } from "./watch/WatchEpisodeEnd";
import { SubtitleMenu } from "./watch/SubtitleMenu";
import DanmakuSettingsPanel from "./watch/DanmakuSettingsPanel";
import WatchDanmuControls from "./watch/WatchDanmuControls";
import { useWatchDanmuSend } from "./watch/useWatchDanmuSend";
import type { SubtitleItem } from "./watch/subtitleTypes";
import { useWatchSubtitleCatalog } from "./watch/useWatchSubtitleCatalog";
import { useWatchSubtitleStyle } from "./watch/useWatchSubtitleStyle";
import { PreparedSubtitleTrack } from "./watch/PreparedSubtitleTrack";
import { AiSubtitleOverlay } from "./watch/AiSubtitleOverlay";
import { useSubtitleFallback } from "./watch/useSubtitleFallback";
import { useWatchSeekControl } from "./watch/useWatchSeekControl";
import type { PlaybackSeek } from "../lib/playbackSeek";
import { playbackControlPauses, playbackConnectionNotice, runPlaybackCommand, type PlaybackCommand } from "../lib/playbackCommand";
import { NETWORK_BUFFER_NOTICE, networkBufferNotice, useWatchBufferGate } from "./watch/useWatchBufferGate";
import { useWatchPlaybackSeek } from "./watch/useWatchPlaybackSeek";
import { useWatchSourceLifecycle } from "./watch/useWatchSourceLifecycle";
import { useWatchAdaptiveQuality } from "./watch/useWatchAdaptiveQuality";
import { useWatchQualityPresentation } from "./watch/useWatchQualityPresentation";
import { WatchBudgetNotice } from "./watch/WatchBudgetNotice";
import { useBrowserClientTranscode } from "./watch/useBrowserClientTranscode";
import { storedPlayerAudio, useWatchAudioTrack } from "./watch/useWatchAudioTrack";
import { WatchSourceMenu } from "./watch/WatchSourceMenu";
import { boundedSourceSwitchStart, buildSourceSwitchUrl, persistSwitchedSourceProgress, resetDetachedVideoSource, selectedRouteVersion, sourceStartupRedirect, SourceSwitchHandoffStore } from "./watch/sourceSwitchHandoff";
import { WatchQualityOptions } from "./watch/WatchQualityOptions";
import { PlayerContextMenu, type PlayerContextMenuAction } from "./watch/PlayerContextMenu";
import { VideoColorPanel } from "./watch/VideoColorPanel";
import { AudioEffectsPanel } from "./watch/AudioEffectsPanel";
import { ShortcutsHelp } from "./watch/ShortcutsHelp";
import { UpdateHistoryPanel } from "./watch/UpdateHistoryPanel";
import { LOCAL_ROOM_BUFFER_NOTICE, localRoomBufferNotice, WatchBufferDownloadSpeed } from "./watch/WatchBufferDownloadSpeed";
import { VideoStatsPanel } from "./watch/VideoStatsPanel";
import "./watch/PlayerPanels.css";
import { AudioEffectsController, DEFAULT_AUDIO_EFFECTS, loadAudioEffects, saveAudioEffects, type AudioEffectSettings } from "../lib/audioEffects";
import { DEFAULT_VIDEO_COLOR, composeVideoFilter, loadVideoColor, saveVideoColor, type VideoColorSettings } from "../lib/videoColor";
import { copyText } from "../lib/clipboard";
import { withTimeParam } from "../lib/shareLink";
import { useWatchProfileChange } from "./watch/useWatchProfileChange";
import { nativeRecoveryProfile, OriginalPackagingSelection } from "../lib/nativeBufferRecovery";
import { forgetOriginalPackaging, startupOriginalPackaging, rememberAdvancingOriginalPackaging } from "../lib/originalPackagingHint";
import PersonDetail from "../components/PersonDetail";
import AiSubtitleDialog from "../components/AiSubtitleDialog";
import HardsubDialog from "../components/HardsubDialog";
import SongRecognitionBadge from "../components/SongRecognitionBadge";
import { useEpisodeAcoustic } from "./watch/useEpisodeAcoustic";
import { DEFAULT_DANMAKU_SETTINGS, normalizeDanmakuSettings } from "../lib/danmakuSettings";
import { nextEpisodeAfter, playbackMediaKey } from "../lib/playerLayout";
import {
  attachNativeHls,
  clearAbortedNativeSource,
  localProgressBucket,
  playbackClientId,
  releaseBurnSubtitleLease,
  seekAheadOfTranscodeFrontier,
  sendTranscodeStop,
  shouldPersistProgress,
  subtitleTrackUrl,
  type ActiveTranscode,
} from "../lib/playerRuntime";
import { WatchControlMenu as ControlMenu } from "./watch/WatchControlMenu";
import { hudIndicatesFastForward, useWatchPlayerInteractions } from "./watch/useWatchPlayerInteractions";
export { mobileGesturePoint } from "./watch/useWatchPlayerInteractions";

/** 回调/异步路径的文案构造统一走组件外 helper：useCallback 体内直接调用跨模块的
 * tNow 会让 React Compiler 的依赖推断失败（Compilation Skipped 级联会把组件内
 * 既有的 Date.now 等按 purity 规则全部报错）；组件外 helper 调用对 Compiler 不透明。 */
const copiedHud = () => tNow("watch.page.copied");
const copyBlockedReason = () => tNow("watch.page.copyBlocked");
const copyFailedHud = (reason: string) => tNow("watch.page.copyFailed", { reason });
const audioFxUnsupportedHud = () => tNow("watch.page.audioFxUnsupported");
const playerNotReadyError = () => tNow("watch.page.playerNotReady");
const stallRecoveryFailedError = () => tNow("watch.page.stallRecoveryFailed");
const rateLimitGiveUpError = () => tNow("watch.page.rateLimitGiveUp");
const offlinePausedError = () => tNow("watch.page.offlinePaused");
const segmentLoadFailedError = (details: string) => tNow("watch.page.segmentLoadFailed", { details });
const authExpiredError = () => tNow("watch.page.authExpired");
const forbiddenPlaybackError = () => tNow("watch.page.forbidden");
const sourceChangedError = () => tNow("watch.page.sourceChanged");
const playbackMediaError = () => tNow("watch.page.mediaError");
const streamInterruptedError = () => tNow("watch.page.streamInterrupted");
const audioTrackUnavailableError = () => tNow("watch.page.audioTrackUnavailable");
const compatNotReadyError = () => tNow("watch.page.compatNotReady");
const autoplayBlockedHud = () => tNow("watch.page.autoplayBlockedHud");
const guestSeekDeniedHud = () => tNow("watch.page.guestSeekDenied");
const defaultRoomName = (title?: string) => tNow("watch.room.defaultName", { title: title || tNow("watch.common.watchTogether") });

import { normalizeSubtitleCandidates, normalizeSubtitleRenderMode, type PlayerSubtitleRenderMode } from "../lib/subtitleMode";
import { WatchRoomSync } from "../lib/watchRoomSync";
import { useWatchRoomMembership } from "./watch/useWatchRoomMembership";
import { GuestPlaybackSync } from "./watch/guestPlaybackSync";
import { bindWatchRoomCoordinator, handleGuestBufferingNotice } from "./watch/watchRoomCoordinator";
import { boundedPlaybackPosition, expectedRoomPosition, GuestCorrectionWindow, GuestDirectStallRecovery, GuestHostBufferGrace, guestPlaybackHeld, GuestSeekIntent, GuestStartupGate } from "../lib/watchRoom";
import {
  initialProfileForMode,
  ladderForSource,
  StallWindow,
  type PlaybackMode,
} from "../lib/playbackPolicy";
import {
  classifyRecoveryKind,
} from "../lib/playbackRecovery";
import { PresentationWatchdog, presentationNudgeTarget } from "../lib/presentationWatchdog";
import type { DirectPresentationRecovery } from "../lib/directPresentation";
import { useWatchDirectPresentationRecovery } from "./watch/directPresentationFallback";
import { armPrepareDeadline } from "../lib/prepareDeadline";
import { boundedStartupSubtitles, watchProgressCompleted } from "../lib/episodeStartup";
import { useWatchStartupReads } from "./watch/useWatchStartupReads";
import { useWatchCommentsGate } from "./watch/useWatchCommentsGate";
import { useWatchPageData } from "./watch/useWatchPageData";
import { useOfflineProgressFlush } from "./watch/useOfflineProgressFlush";
import { planManualStartup, readManualQuality, writeManualQuality } from "../lib/manualQuality";
import { useEpisodeDanmaku } from "./watch/useEpisodeDanmaku";
import { useWatchPageObservation } from "./watch/useWatchPageObservation";
import { useWatchFrameHold } from "./watch/watchFrameHold";
import { WatchPlaybackError } from "./watch/WatchPlaybackError";
import { useWatchVideoFrames } from "./watch/useWatchVideoFrames";
import { originalVideoRequest } from "./watch/originalVideoRequest";
import type { PlaybackAudioTrack, TranscodeStatus, VideoMeta, VideoSource } from "./watch/videoTypes";
import { PlayerTimeline, SourceActionPosition, playbackDuration } from "../lib/playerTimeline";
import { deferInternalSeekWaiting, ignoreTransientWaiting } from "../lib/waitingState";
import { createPlaybackHls } from "../lib/playbackHls";
import { transcodeAttachment } from "./watch/transcodeAttachment";
import { preferAdaptiveStartup } from "./watch/measuredStartup";
import { connectAdaptiveHls, type AdaptiveAttachment } from "./watch/connectAdaptiveHls";
import { loadHlsRuntime, preloadMuxedHlsRuntime, usesMuxedTranscodeRuntime } from "../lib/hlsRuntime";
import { abortable } from "../lib/abortable";
import { reconcileLateTranscodeLease } from "./watch/lateTranscodeLease";
import { useManualQualitySwitch } from "./watch/useManualQualitySwitch";
import type { PreparedQualityHandoff } from "./watch/manualQualityHandoff";
import { prepareTranscode } from "./watch/transcodePreparation";
import { HardwarePlaybackRecovery } from "./watch/hardwarePlaybackRecovery";
import { useWatchTranscodeRecovery } from "./watch/useWatchTranscodeRecovery";
import { useWatchTranscodeHeartbeat } from "./watch/useWatchTranscodeHeartbeat";
import { useWatchTranscodeLeaseHealth } from "./watch/transcodeLeaseHealth";
import { hasPendingMediaRequest, readMediaHttpError } from "../lib/hlsRequestGate";
import { hlsStartupPosition, SourcePlaybackProgress, transcodeStartupPosition } from "../lib/startupPlayback";
import { readNetworkHint, saveNetworkHint, clearNetworkHint, constrainedStartupProfile, startupProfile } from "../lib/networkHint";
import { WatchProgressPeers, type WatchPeerState } from "../lib/watchProgressPeers";
import { HlsRecoveryController, autoRetryableGiveUp } from "../lib/hlsRecovery";
import { decideStopOnSupersede, LeaseSession, replaceKeysFor } from "../lib/transcodeLease";
import { videoBufferedAhead } from "../lib/prebufferGate";
import { localWatchKey, watchMediaKey } from "../lib/watchProgress";
import { migrateLegacyPending, persistWatchKeepalive, queuePendingProgress, queueWatchEvent } from "../lib/offlineProgress";
import { playerMetrics } from "../lib/playerMetrics";
import type { DanmakuFontEntry, DanmakuSettings, Preferences, User, WatchRoomState } from "../types";

// 转码准备（含轮询/恢复）的墙钟预算；轮询次数只是空转上限。
const TRANSCODE_PREPARE_DEADLINE_MS = 90_000;

export { installmentResumeTarget } from "./watch/installmentNavigation";

export default function WatchPage({ user, preferences, onPreferences }: { user: User; preferences: Preferences; onPreferences: (patch: Partial<Preferences>) => void }) {
  const isGuest = user.role === "guest";
  const [params] = useSearchParams();
  const requestedSourceVersion = selectedRouteVersion(useLocation().state);
  // B2 目录码: 播放页消费的目录数据文案(集名兜底/来源标签/篇章标签)经 useT 订阅。
  const t = useT();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const bangumiId = Number(params.get("bangumi_id") || 0);
  const episode = Number(params.get("episode") || 0);
  const file = Number(params.get("file") || 0);
  // SP 与正片共用集号: kind 贯穿候选解析/字幕/转码/进度键。
  const episodeKind: "tv" | "sp" = params.get("kind") === "sp" ? "sp" : "tv";
  const requestedRoomId = isGuest ? "" : params.get("room") || "";
  const autoplayRequested = params.get("autoplay") === "1";
  const startupIdentity = `${user.id}:${bangumiId}:${episode}:${file}${episodeKind === "sp" ? ":sp" : ""}${requestedSourceVersion ? `:${requestedSourceVersion}` : ""}`;
  const audioEpisodeKey = `${user.id}:${bangumiId}:${episodeKind}:${episode}`;
  const { actions: playbackAudio, attached: attachedAudio } = useWatchAudioTrack();
  const clientTranscode = useBrowserClientTranscode(startupIdentity, preferences.player_client_transcode !== false);
  const { visible: episodeEnded, finish: finishEpisode, dismiss: dismissEpisodeEnd } = useWatchEpisodeEnd(startupIdentity);
  const watchPageRef = useWatchPageObservation(startupIdentity);
  const { commentsReady, dataGateRef } = useWatchCommentsGate(startupIdentity);
  const { catalogItem, cast, staff, episodeMedia, episodes, seriesEntries, seriesKey, installmentLabel: rawInstallmentLabel, installmentKind, installmentSeason, installmentArc, watchProgress, setWatchProgress, watchProgressReady } = useWatchPageData(user.id, bangumiId);
  // B2 目录码: 有 kind 时按 kind/season/arc 组合渲染(各语言一致); 旧后端无 kind
  // 时按存量中文 label 原样; 完全无数据时回退「正片」。
  const installmentLabel = installmentKind
    ? installmentLabelOf(installmentKind, installmentSeason, installmentArc, t)
    : rawInstallmentLabel || t("catalog.installment.main");
  const videoRef = useRef<HTMLVideoElement>(null);
  const theaterRef = useRef<HTMLDivElement>(null);
  const hlsRef = useRef<import("hls.js").default | null>(null);
  const sourceStartRef = useRef(0);
  const sourceIsHlsRef = useRef(false);
  const seekingRef = useRef(false);
  const seekResumeRef = useRef(false);
  const audioSaveTimerRef = useRef<number | null>(null);
  const playbackIntentRef = useRef(autoplayRequested);
  const transcodeAttemptRef = useRef(0);
  const leaseOwnerDisposedRef = useRef(false);
  useEffect(() => {
    leaseOwnerDisposedRef.current = false;
    return () => { leaseOwnerDisposedRef.current = true; };
  }, []);
  const newestStartedLeaseKeyRef = useRef<string | null>(null);
  const deferredLeaseStopsRef = useRef(new Map<string, ActiveTranscode>());
  const activeTranscodeRef = useRef<ActiveTranscode | null>(null);
  const transcodedUntilRef = useRef(0);
  const recoverStalledTranscodeRef = useRef<(fromVisibility?: boolean) => void>(() => {});
  const roomRoleRef = useRef<"host" | "guest" | null>(null);
  const roomHostStateRef = useRef<WatchRoomState | null>(null);
  const [roomCoordinator] = useState(() => new WatchRoomSync());
  const [coordinatedMedia, setCoordinatedMedia] = useState("");
  const coordinatedStartupRef = useRef("");
  const roomStartupUntilRef = useRef(0);
  const roomBufferingRef = useRef(false);
  const [guestPlayback] = useState(() => new GuestPlaybackSync());
  const guestStartupGateRef = useRef(new GuestStartupGate());
  const guestCorrectionWindowRef = useRef(new GuestCorrectionWindow());
  const guestSeekIntentRef = useRef(new GuestSeekIntent());
  const guestHostBufferGraceRef = useRef(new GuestHostBufferGrace());
  const guestDirectStallRef = useRef(new GuestDirectStallRecovery());
  const guestLocallyStarvedRef = useRef(false);
  const loadingRef = useRef(true);
  const [meta, setMeta] = useState<VideoMeta | null>(null);
  const [error, setError] = useState<string | Error>("");
  const frameHold = useWatchFrameHold(`${bangumiId}:${episode}:${episodeKind}`, error instanceof Error ? error.message : error);
  const bindHeldFrame = useCallback((node: HTMLCanvasElement | null) => frameHold.bind(node), [frameHold]);
  const [loading, setLoading] = useState(true);
  const [bgmRateOpen, setBgmRateOpen] = useState(false);
  const openBgmRate = useCallback(() => setBgmRateOpen(true), []);
  const [playing, setPlaying] = useState(false);
  const [playbackRequested, setPlaybackRequested] = useState(autoplayRequested);
  const audioStorageKey = `ab-player-audio:${user.id}`;
  const [initialAudio] = useState(() => storedPlayerAudio(audioStorageKey));
  const [muted, setMuted] = useState(initialAudio.muted);
  const [volume, setVolume] = useState(initialAudio.volume);
  const mutedRef = useRef(initialAudio.muted);
  const volumeRef = useRef(initialAudio.volume);
  const [timeline] = useState(() => new PlayerTimeline());
  const actionPosition = useMemo(() => new SourceActionPosition(startupIdentity), [startupIdentity]);
  const setCurrent = useCallback((position: number) => timeline.update(position), [timeline]);
  const [duration, setDuration] = useState(0);
  useEffect(() => { timeline.update(timeline.getSnapshot().position, duration); }, [duration, timeline]);
  const [quality, setQuality] = useState<number | null>(null);
  const [speed, setSpeed] = useState(1);
  const subtitleUserSelectedRef = useRef(false);
  const [subtitleTrackGeneration, setSubtitleTrackGeneration] = useState(0);
  const [subtitleId, setSubtitleId] = useState<string | null>(null);
  const [subtitleRenderMode, setSubtitleRenderMode] = useState<PlayerSubtitleRenderMode>("track");
  const subtitleSelectionRef = useRef({ id: subtitleId, renderMode: subtitleRenderMode });
  useEffect(() => { subtitleSelectionRef.current = { id: subtitleId, renderMode: subtitleRenderMode }; }, [subtitleId, subtitleRenderMode]);
  const [subtitleLoading, setSubtitleLoading] = useState(false);
  const [subtitleError, setSubtitleError] = useState("");
  const { items: subtitleItems, loading: subtitleCatalogLoading, error: subtitleCatalogError, beginStartup: beginSubtitleStartup, refresh: refreshSubtitleCatalog } = useWatchSubtitleCatalog(startupIdentity, bangumiId, episode, file, episodeKind, requestedSourceVersion ?? meta?.file.source_version);
  const [sourceStartTime, setSourceStartTime] = useState(0);
  const [danmakuSettings, setDanmakuSettings] = useState<DanmakuSettings>(() => normalizeDanmakuSettings(preferences.danmaku_settings));
  const danmakuSettingsRef = useRef<DanmakuSettings>(danmakuSettings);
  const [danmakuFonts, setDanmakuFonts] = useState<DanmakuFontEntry[]>([]);
  const subStyle = useWatchSubtitleStyle({ preferences, onPreferences, fonts: danmakuFonts });
  const { subtitleStyle, subtitleOffset, setSubtitleOffset, customFontFamily, syncSubtitleStyleFromPreferences } = subStyle;
  const [danmakuFontsLoaded, setDanmakuFontsLoaded] = useState(false);
  const [danmakuFontsLoading, setDanmakuFontsLoading] = useState(false);
  const [danmakuFontsError, setDanmakuFontsError] = useState("");
  const danmakuFontsRequestRef = useRef<Promise<void> | null>(null);
  const { danmakuEnabled, setDanmakuEnabled, danmakuPayload, danmakuLoading, danmakuError, setDanmakuError, danmakuMatchOpen, setDanmakuMatchOpen, chooseDanmaku, refreshDanmaku } = useEpisodeDanmaku(user.id, bangumiId, episode, file, preferences.danmaku_enabled, episodeKind);
  const songBadgeEnabled = preferences.song_badge_enabled !== false;
  const { segments: acousticSegments, timelineSegments: acousticTimelineSegments } = useEpisodeAcoustic({ bangumiId, episode, file, episodeKind, enabled: songBadgeEnabled, isGuest });
  const [acousticTime, setAcousticTime] = useState(0);
  const [mediaElement, setMediaElement] = useState<HTMLVideoElement | null>(null);
  const danmuComposer = useWatchDanmuSend({
    identity: startupIdentity, account: user.id, allowed: !isGuest,
    media: { bangumi_id: bangumiId, episode, file, episode_kind: episodeKind },
    position: () => sourceStartRef.current + (videoRef.current?.currentTime || 0),
  });
  // 右键菜单与播放器面板 (2026-11-04): 菜单锚点 + 当前打开的面板。
  const [contextMenuAnchor, setContextMenuAnchor] = useState<{ x: number; y: number } | null>(null);
  const [playerPanel, setPlayerPanel] = useState<"color" | "audio" | "shortcuts" | "history" | "stats" | null>(null);
  const [videoColor, setVideoColor] = useState<VideoColorSettings>({ ...DEFAULT_VIDEO_COLOR });
  const [audioFx, setAudioFx] = useState<AudioEffectSettings>({ gain: DEFAULT_AUDIO_EFFECTS.gain, eq: [...DEFAULT_AUDIO_EFFECTS.eq] });
  const audioControllerRef = useRef<AudioEffectsController | null>(null);
  const [roomId, setRoomId] = useState(requestedRoomId);
  const roomIdRef = useRef(requestedRoomId);
  useEffect(() => { roomIdRef.current = roomId; }, [roomId]);
  const [roomRole, setRoomRole] = useState<"host" | "guest" | null>(null);
  const [selectedPersonId, setSelectedPersonId] = useState<number | null>(null);
  const [roomWaiting, setRoomWaiting] = useState("");
  const lastProgressSave = useRef(0);
  const lastLocalProgressBucket = useRef<number | null>(null);
  const resumeAt = useRef(0);
  const sourceSwitchHandoffRef = useRef(new SourceSwitchHandoffStore());
  const authoritativeStartRef = useRef(false);
  const metaDurationRef = useRef(0);
  const hasPlayedRef = useRef(false);
  const currentPlaybackPosition = useCallback(() => seekingRef.current
    ? timeline.getSnapshot().position
    : videoRef.current?.error ? actionPosition.recovery(timeline.getSnapshot().position)
    : actionPosition.read(videoRef.current, sourceStartRef.current, timeline.getSnapshot().position,
      !loadingRef.current), [actionPosition, timeline]);
  const recoveryPlaybackPosition = useCallback(() => actionPosition.recovery(timeline.getSnapshot().position), [actionPosition, timeline]);
  const sourcePlaybackRef = useRef(new SourcePlaybackProgress());

  // ── 弱网策略状态 ──────────────────────────────────────────────
  const preferencesRef = useRef(preferences);
  useEffect(() => { preferencesRef.current = preferences; }, [preferences]);
  const playbackModeStorageKey = `ab-player-mode:${user.id}`;
  const [playbackMode, setPlaybackModeState] = useState<PlaybackMode>(() => {
    try {
      const stored = localStorage.getItem(playbackModeStorageKey);
      if (stored === "auto" || stored === "data-saver" || stored === "original" || stored === "manual") return stored;
    } catch { /* localStorage 不可用时按默认自动模式。 */ }
    return preferences.player_playback_mode || "auto";
  });
  const playbackModeRef = useRef<PlaybackMode>(playbackMode);
  const activeProfileRef = useRef<string | null>(null);
  const [connectionState, setConnectionState] = useState<"online" | "offline" | "recovering">("online");
  const offlineSinceRef = useRef(0);
  const playbackTerminalRef = useRef(false);
  // 网络类自动放弃的时间戳: 区分 onGiveUp(可自动复位) 与 quota/auth 等
  // terminal(重试无意义, 不复位). 0 = 无待复位的网络放弃.
  const networkGiveUpAtRef = useRef(0);
  const lastSourceStartAtRef = useRef(0);
  const stallWindowRef = useRef(new StallWindow());
  const downgradeCooldownUntilRef = useRef(0);
  const switchToProfileRef = useRef<((profileId: string, reason?: string) => Promise<void>) | null>(null);
  const setPlaybackMode = useCallback((mode: PlaybackMode) => {
    playbackModeRef.current = mode;
    setPlaybackModeState(mode);
    try { localStorage.setItem(playbackModeStorageKey, mode); } catch { /* ignore */ }
    if (!isGuest) endpoints.patchPreferences({ player_playback_mode: mode }).catch(() => undefined);
  }, [isGuest, playbackModeStorageKey]);
  const setProfileSelection = useCallback((profileId: string | null) => {
    activeProfileRef.current = profileId;
  }, []);
  const sessionStartRef = useRef(0);
  // 会话起点即组件挂载：首帧延迟从这里起算（渲染期不取时间，挂载 effect 里锚定）。
  useEffect(() => {
    playerMetrics();
    if (!sessionStartRef.current) sessionStartRef.current = Date.now();
  }, []);
  const profileLadder = useMemo(
    () => ladderForSource(Number(meta?.file.height || 0)),
    [meta],
  );
  const profileLadderRef = useRef(profileLadder);
  useEffect(() => {
    profileLadderRef.current = profileLadder;
  }, [profileLadder]);
  const pollAbortRef = useRef<AbortController | null>(null);
  const cancelManualPreparationRef = useRef<() => void>(() => {});
  const qualityPresentation = useWatchQualityPresentation(mediaElement, playbackMode, loading, {
    setQuality, setMode: setPlaybackMode, fallbackHeight: quality || Number(meta?.file.height || 0) || null,
    persistManualHeight: (height) => writeManualQuality(user.id, height),
    readStream: () => ({ isHls: sourceIsHlsRef.current, hls: hlsRef.current, profileId: activeProfileRef.current,
      pending: loadingRef.current || Boolean(pollAbortRef.current) }),
    requestManual: (height) => switchQuality(height, true),
  });
  const qualityRef = useRef<number | null>(null);
  const hlsRecoveryControllerRef = useRef<HlsRecoveryController | null>(null);
  const [adaptiveQuality, measuredRendition, networkLimited, budgetNoticeKind] = useWatchAdaptiveQuality(playbackMode, {
    read: () => {
      const video = videoRef.current;
      if (!video) return null;
      return { mode: playbackModeRef.current, video, hls: hlsRef.current,
        sourceHeight: Number(meta?.file.height || 0), sourceHasPlayed: sourcePlaybackRef.current.started,
        sourceStartedAt: lastSourceStartAtRef.current, loading: loadingRef.current, polling: Boolean(pollAbortRef.current),
        intent: playbackIntentRef.current, terminal: playbackTerminalRef.current || Boolean(hlsRecoveryControllerRef.current?.isGivenUp),
        hostPaused: guestPlaybackHeld(roomRoleRef.current, roomHostStateRef.current),
        cooldownUntil: downgradeCooldownUntilRef.current, profileId: activeProfileRef.current,
        ladder: profileLadderRef.current, manualHeight: qualityRef.current, controlledSeeking: seekingRef.current,
        saveData: (navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData === true,
        stalls: stallWindowRef.current.countFor(video.currentSrc || video.src, video.playbackRate || 1) };
    },
    changeProfile: (id, reason) => { void switchToProfileRef.current?.(id, reason); },
    coolUntil: (at) => { downgradeCooldownUntilRef.current = at; },
    clearStalls: () => stallWindowRef.current.reset(),
    record: (kind, value, detail) => playerMetrics().record(kind, value, detail),
    trace: (summary) => playerMetrics().setAbrObservation(summary),
  }, mediaElement);
  useEffect(() => {
    const connection = (navigator as Navigator & { connection?: EventTarget }).connection;
    const changed = () => { clearNetworkHint(); adaptiveQuality.reset(); };
    connection?.addEventListener("change", changed);
    return () => connection?.removeEventListener("change", changed);
  }, [adaptiveQuality]);
  const compatiblePlaybackRef = useRef<(
    startTime?: number, targetQuality?: number | null, burnSubtitle?: string | null,
    profileOverride?: string | null, replaceKeys?: string[], packaging?: 'original-hls', packagingSourceHeight?: number, softwareRecovery?: { signal: AbortSignal; failedKey: string }, prepared?: PreparedQualityHandoff, coordinationSignal?: AbortSignal, authoritativePosition?: boolean,
  ) => Promise<boolean>>(() => Promise.resolve(false));
  const hardwareRecoveryRef = useRef(new HardwarePlaybackRecovery());
  const originalPackagingRef = useRef(new OriginalPackagingSelection());
  useEffect(() => { qualityRef.current = quality; }, [quality]);
  const hlsStableResetRef = useRef<() => void>(() => {});
  const directPresentationRef = useRef<DirectPresentationRecovery | null>(null);
  // 稳定租约身份（挂载期不变）与请求取消句柄。
  const leaseSessionRef = useRef(new LeaseSession(playbackClientId()));
  // 离线进度按账号隔离；挂载时迁移旧的全局队列。
  const progressAccountId = user.id || "anonymous";
  useEffect(() => {
    migrateLegacyPending(progressAccountId);
  }, [progressAccountId]);
  // ---- 右键菜单面板状态 (2026-11-04): 色彩/音效按账号加载本机持久化 ----
  useEffect(() => {
    setVideoColor(loadVideoColor(progressAccountId));
    setAudioFx(loadAudioEffects(progressAccountId));
  }, [progressAccountId]);
  const peerStateProvider = useRef<() => WatchPeerState | null>(() => null);
  const progressPeersRef = useRef<WatchProgressPeers | null>(null);
  useEffect(() => {
    peerStateProvider.current = () => {
      const position = currentPlaybackPosition();
      return Number.isFinite(position) && position > 0
        ? { account: progressAccountId, bangumiId, episode, kind: episodeKind, file, position } : null;
    };
  }, [bangumiId, currentPlaybackPosition, episode, episodeKind, file, progressAccountId]);
  useEffect(() => {
    const peers = new WatchProgressPeers(() => peerStateProvider.current());
    peers.start();
    progressPeersRef.current = peers;
    return () => {
      peers.close();
      if (progressPeersRef.current === peers) progressPeersRef.current = null;
    };
  }, []);
  const peerPosition = useCallback(() => progressPeersRef.current?.furthest({
    account: progressAccountId, bangumiId, episode, kind: episodeKind, file,
  }) ?? Promise.resolve(null), [bangumiId, episode, episodeKind, file, progressAccountId]);
  // 同账号同集的第二个页面不得把进度写回落后位置：保存时取在播页面最远点。
  const furthestProgressPosition = useCallback((position: number) => {
    const peer = progressPeersRef.current?.furthestKnown({ account: progressAccountId, bangumiId, episode, kind: episodeKind, file });
    return peer !== null && peer !== undefined && Number.isFinite(peer) ? Math.max(position, peer) : position;
  }, [bangumiId, episode, episodeKind, file, progressAccountId]);
  useEffect(() => { saveVideoColor(progressAccountId, videoColor); }, [progressAccountId, videoColor]);
  useEffect(() => {
    const controller = audioControllerRef.current ?? (audioControllerRef.current = new AudioEffectsController());
    saveAudioEffects(progressAccountId, audioFx);
    // 元素按 playbackMediaKey 重建后按需重建链路; 默认状态不创建 AudioContext。
    if (mediaElement) controller.apply(mediaElement, audioFx);
  }, [mediaElement, audioFx, progressAccountId]);
  useEffect(() => () => { audioControllerRef.current?.close(); audioControllerRef.current = null; }, []);
  // 精准空降: URL t= 秒参数在每个新视频元素上应用一次(房客进度由房主控制)。
  const appliedTimeParamRef = useRef<HTMLVideoElement | null>(null);
  useEffect(() => {
    // 经 ref 取节点(react-hooks/immutability: 不得改 state 持有的 DOM 节点)。
    const element = videoRef.current;
    if (!element || appliedTimeParamRef.current === element) return;
    appliedTimeParamRef.current = element;
    const seconds = Number(params.get("t"));
    if (!Number.isFinite(seconds) || seconds <= 0 || roomRoleRef.current === "guest") return;
    const applyTime = () => {
      const local = seconds - (sourceStartRef.current || 0);
      if (local > 0 && local < (element.duration || Number.POSITIVE_INFINITY)) element.currentTime = local;
    };
    if (element.readyState >= 1) applyTime();
    else element.addEventListener("loadedmetadata", applyTime, { once: true });
  }, [mediaElement, params]);
  const flushOfflineProgress = useOfflineProgressFlush(progressAccountId);
  const playbackSeekOwnerRef = useRef<PlaybackSeek | null>(null);
  const firstFrameAtRef = useRef(0);
  const { bufferGateTimerRef, bufferGateEvaluateRef, bufferGateWaitStartRef, bufferNotice, setBufferNotice,
    transcodeCatchingUp, setTranscodeCatchingUp, autoplayBlocked, observedAdvance, cancel: cancelBufferedAutoplay,
    schedule: scheduleBufferedAutoplay } = useWatchBufferGate(startupIdentity, {
    snapshot: () => ({ video: videoRef.current, terminal: Boolean(error) || playbackTerminalRef.current || Boolean(hlsRecoveryControllerRef.current?.isGivenUp),
      hostPaused: roomCoordinator.holding || guestPlaybackHeld(roomRoleRef.current, roomHostStateRef.current),
      preparing: Boolean(pollAbortRef.current) || performance.now() < roomStartupUntilRef.current,
      duration: metaDurationRef.current, sourceStart: sourceStartRef.current, active: Boolean(activeTranscodeRef.current),
      resumePending: resumeAt.current > sourceStartRef.current + (videoRef.current?.currentTime || 0) + 0.25,
      requestPending: hasPendingMediaRequest(hlsRef.current),
      frontier: transcodedUntilRef.current, completedEnd: activeTranscodeRef.current?.completedEnd, firstFrame: firstFrameAtRef.current, mode: playbackModeRef.current,
      guest: roomRoleRef.current === "guest", burn: subtitleRenderMode === "burn", file: meta?.file, quality,
      fallbackProfile: nativeRecoveryProfile({ mode: playbackModeRef.current, sourceHeight: Number(meta?.file.height || 0),
        multiVariant: Boolean(meta?.playback_profiles?.multi_variant_available), bandwidthKbps: readNetworkHint(),
        fallbackProfile: initialProfileForMode("auto", profileLadderRef.current)?.id ?? null }) ?? undefined,
      weak: stallWindowRef.current.count > 0 || (adaptiveQuality.throughputKbps() ?? readNetworkHint() ?? Infinity) < 900
        || (navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData === true }),
    attempt: () => transcodeAttemptRef.current, intent: () => playbackIntentRef.current, seeking: () => seekingRef.current,
    position: recoveryPlaybackPosition, recover: (...args) => compatiblePlaybackRef.current(...args),
    startLoad: () => hlsRef.current?.startLoad(), failed: reason => { setError(String(reason)); setLoading(false); },
    rejected: () => dataGateRef.current?.prepared(false), record: (kind, value, detail) => playerMetrics().record(kind, value, detail),
  });

  useEffect(() => {
    loadingRef.current = loading;
  }, [loading]);

  const updatePlaybackIntent = useCallback((value: boolean) => {
    playbackIntentRef.current = value;
    if (value) dismissEpisodeEnd();
    else {
      hardwareRecoveryRef.current.cancel();
      cancelBufferedAutoplay();
      cancelManualPreparationRef.current();
      roomBufferingRef.current = false;
      playbackSeekOwnerRef.current?.cancel("intent");
      dataGateRef.current?.prepared(false);
    }
    setPlaybackRequested(value);
  }, [cancelBufferedAutoplay, dataGateRef, dismissEpisodeEnd]);

  useEffect(() => {
    roomRoleRef.current = roomRole;
    // 暴露给验收 harness：一起看前置断言读取本连接的协商角色。
    (window as unknown as { __aniplayerRoomRole?: string | null }).__aniplayerRoomRole = roomRole;
  }, [roomRole]);

  useEffect(() => {
    roomIdRef.current = requestedRoomId;
    setRoomId(requestedRoomId);
  }, [requestedRoomId]);

  const bindVideoElement = useCallback((node: HTMLVideoElement | null) => {
    videoRef.current = node;
    if (node) {
      node.volume = volumeRef.current;
      node.muted = mutedRef.current;
    }
    setMediaElement(node);
  }, []);

  const completeInitialSource = useCallback(() => {
    dataGateRef.current?.prepared(playbackIntentRef.current);
    guestPlayback.sourceReady();
  }, [dataGateRef, guestPlayback]);

  const sourceLifecycle = useWatchSourceLifecycle(actionPosition.identity, {
    resume: resumeAt, action: actionPosition,
    guest: () => roomRoleRef.current === "guest", intent: () => playbackIntentRef.current,
    position: currentPlaybackPosition, sourceStart: () => sourceStartRef.current, duration: () => metaDurationRef.current,
    preparing: () => Boolean(pollAbortRef.current), hls: () => sourceIsHlsRef.current,
    metadata: () => Boolean(meta), terminal: () => playbackTerminalRef.current || Boolean(hlsRecoveryControllerRef.current?.isGivenUp),
    completeSource: () => completeInitialSource(), schedule: () => scheduleBufferedAutoplayRef.current("seek"),
    retry: () => scheduleRecoveryRetryRef.current(), prepare: value => compatiblePlaybackRef.current(value),
    setPosition: setCurrent, setDuration: value => { metaDurationRef.current = value; setDuration(value); },
    loading: value => { loadingRef.current = value; setLoading(value); },
    fail: message => { setError(message); setLoading(false); },
    record: (kind, value, detail) => playerMetrics().record(kind, value, detail),
  });

  useWatchVideoFrames(mediaElement, { sourcePlaybackRef, firstFrameAtRef, hasPlayedRef, dataGateRef, sourceStartRef, seekRef: playbackSeekOwnerRef,
    acceptsFrame: sourceLifecycle.acceptsFrame,
    onPresented: (video, time, at) => { if (video === videoRef.current) frameHold.presented(video, time, at); },
    onPlaybackProgress: (video) => {
      sourceLifecycle.observed(video);
      manualQuality.observe(video);
      if (observedAdvance(video) && loadingRef.current) { loadingRef.current = false; setLoading(false); }
    },
    onAdvance: () => rememberAdvancingOriginalPackaging({ account: progressAccountId, bangumiId, episode, kind: episodeKind, file, source: meta?.file },
      originalPackagingRef.current.selected(watchMediaKey(bangumiId, episode, file, episodeKind)), sourceIsHlsRef.current) });

  const rememberAudio = useCallback((nextVolume: number, nextMuted: boolean, persist = true) => {
    const safeVolume = Number.isFinite(nextVolume) ? Math.max(0, Math.min(1, nextVolume)) : 1;
    const unchanged = volumeRef.current === safeVolume && mutedRef.current === nextMuted;
    volumeRef.current = safeVolume;
    mutedRef.current = nextMuted;
    if (!unchanged) {
      setVolume(safeVolume);
      setMuted(nextMuted);
    }
    if (!unchanged || !persist) {
      // 隐私模式/配额不足时 setItem 会抛错：音量仍是本会话状态，只是不能跨会话记忆。
      try { localStorage.setItem(audioStorageKey, JSON.stringify({ volume: safeVolume, muted: nextMuted })); } catch { /* 忽略 */ }
    }
    if (!persist) return;
    if (unchanged && audioSaveTimerRef.current !== null) return;
    if (audioSaveTimerRef.current) window.clearTimeout(audioSaveTimerRef.current);
    audioSaveTimerRef.current = window.setTimeout(() => {
      audioSaveTimerRef.current = null;
      if (!isGuest) endpoints.patchPreferences({ player_volume: safeVolume, player_muted: nextMuted }).catch(() => undefined);
    }, 350);
  }, [audioStorageKey, isGuest]);

  const originalSource = useMemo(() => originalVideoRequest(bangumiId, episode, file, episodeKind, requestedSourceVersion),
    [bangumiId, episode, file, episodeKind, requestedSourceVersion]);
  useWatchDirectPresentationRecovery({
    identity: startupIdentity,
    video: mediaElement,
    directUrl: originalSource.url(),
    controllerRef: directPresentationRef,
    ownsDirectSource: (video) => {
      const assignedSource = video.getAttribute("src");
      return videoRef.current === video && !hlsRef.current && !activeTranscodeRef.current && !pollAbortRef.current
        && assignedSource !== null && new URL(assignedSource, window.location.origin).href === new URL(originalSource.url(), window.location.origin).href;
    },
    absolutePosition: currentPlaybackPosition,
    intent: () => playbackIntentRef.current,
    terminal: () => playbackTerminalRef.current,
    controlledSeeking: () => seekingRef.current,
    loading: () => loadingRef.current,
    guest: () => roomRoleRef.current === "guest",
    hasPlayed: () => hasPlayedRef.current,
    bufferGateActive: () => bufferGateTimerRef.current !== null,
    reload: (position) => {
      resumeAt.current = position;
      actionPosition.begin(position);
      setCurrent(position);
      loadingRef.current = true;
      setLoading(true);
      setError("");
      mediaElement?.load();
    },
    fallbackToTranscode: (position) => {
      originalPackagingRef.current.clear();
      if (meta?.file) forgetOriginalPackaging({ account: progressAccountId, bangumiId, episode, kind: episodeKind, file, source: meta.file });
      clientTranscode.reject(startupIdentity);
      return compatiblePlaybackRef.current(position, qualityRef.current, subtitleRenderMode === "burn" ? subtitleId : null, null);
    },
    terminalError: (message) => {
      playbackTerminalRef.current = true;
      mediaElement?.pause();
      setLoading(false);
      setBufferNotice(null);
      setError(message);
    },
    record: (kind, value, detail) => playerMetrics().record(kind, value, detail),
  });
  const selectedSubtitleItem = useMemo(
    () => subtitleItems.find((item) => item.id === subtitleId) ?? null,
    [subtitleItems, subtitleId],
  );
  const isAiGeneratedSubtitle = Boolean(
    selectedSubtitleItem?.ai_generated
    || selectedSubtitleItem?.name?.startsWith("[aniplayer生成]"),
  );
  const subtitleUrl = subtitleId && subtitleRenderMode === "track"
    ? subtitleTrackUrl({
      bangumiId,
      episode,
      file,
      kind: episodeKind,
      sourceVersion: requestedSourceVersion ?? meta?.file.source_version,
      subtitleId,
      offset: isAiGeneratedSubtitle ? 0 : subtitleOffset,
      sourceStartTime,
    })
    : null;

  const progressKey = localWatchKey(progressAccountId, bangumiId, episode, file, episodeKind);
  const sourcePreferenceKey = `${bangumiId}:${episode}${episodeKind === "sp" ? "::sp" : ""}`;
  const qualityOptions = useMemo(
    () => meta?.file.quality_options || [{ height: meta?.file.height || 1080, label: `${meta?.file.height || 1080}P` }],
    [meta],
  );
  // SP 与正片共用集号: 当前行/下一集按 kind 匹配, 否则 SP 播放页会当成正片第 1 集。
  const currentEpisode = useMemo(
    () => episodes.find((item) => (item.kind || "tv") === episodeKind && Number(item.episode) === Number(episode)),
    [episode, episodeKind, episodes],
  );
  const nextEpisode = useMemo(
    () => nextEpisodeAfter(episodes, episode, episodeKind),
    [episode, episodeKind, episodes],
  );
  const selectedDanmakuFont = useMemo(
    () => danmakuFonts.find((font) => font.id === danmakuSettings.font_id),
    [danmakuFonts, danmakuSettings.font_id],
  );

  const loadDanmakuFonts = useCallback(() => {
    if (danmakuFontsLoaded || danmakuFontsRequestRef.current) return;
    setDanmakuFontsLoading(true);
    setDanmakuFontsError("");
    const request = endpoints.danmakuFonts()
      .then((payload) => {
        setDanmakuFonts(payload.fonts || []);
        setDanmakuFontsLoaded(true);
      })
      .catch((reason) => {
        setDanmakuFontsError(reason instanceof Error ? reason.message : String(reason));
      })
      .finally(() => {
        setDanmakuFontsLoading(false);
        danmakuFontsRequestRef.current = null;
      });
    danmakuFontsRequestRef.current = request;
  }, [danmakuFontsLoaded]);

  const { controls, openMenu, setOpenMenu, showControls, holdControls, releaseControls,
    showGestureHud, fullscreen, softFullscreen, webLandscape, brightness, gestureHud, toggleFullscreen,
    handleSurfaceClick, handleSurfaceDoubleClick, handleGestureStart, handleGestureMove, finishGesture, stopTouchGesture,
    isMobileGesture, clearKeyboard } = useWatchPlayerInteractions({
      identity: startupIdentity, video: videoRef, theater: theaterRef, role: () => roomRoleRef.current,
      loading: () => loadingRef.current, intent: () => playbackIntentRef.current,
      updateIntent: value => updatePlaybackIntent(value), recover: () => scheduleBufferedAutoplayRef.current('recover'),
      rememberAudio: (volume, muted) => rememberAudio(volume, muted),
      togglePlay: () => { void togglePlay(); }, toggleDanmaku: () => { void toggleDanmaku(); },
      position: () => currentPlaybackPosition(), duration: () => metaDurationRef.current || duration,
      seekResume: value => { seekResumeRef.current = value; },
      previewSeek: target => previewSeek(target), commitSeek: (target, delay, shortcut) => commitSeek(target, delay, shortcut),
    });
  /** 右键菜单动作分发 (2026-11-04)。 */
  const handlePlayerMenuAction = useCallback((action: PlayerContextMenuAction) => {
    if (action === "copy-time-link") {
      const video = videoRef.current;
      const seconds = video ? Math.max(0, Math.floor(video.currentTime + (sourceStartRef.current || 0))) : 0;
      void copyText(withTimeParam(window.location.href, seconds)).then((result) => {
        showGestureHud(result.ok ? copiedHud() : copyFailedHud(result.reason || copyBlockedReason()), true);
      });
      return;
    }
    if (action === "audio") {
      const controller = audioControllerRef.current ?? (audioControllerRef.current = new AudioEffectsController());
      // 打开面板即视为用户手势: 预热 AudioContext(省去首次拖滑杆时的静音窗口)。
      if (!controller.ensureContext() || !controller.supported) {
        showGestureHud(audioFxUnsupportedHud(), true);
        return;
      }
    }
    setPlayerPanel(action);
  }, [showGestureHud]);
  useEffect(() => {
    if (openMenu === "danmaku" || openMenu === "subtitles" || danmakuSettings.font_id || subtitleStyle.font_id) loadDanmakuFonts();
  }, [danmakuSettings.font_id, subtitleStyle.font_id, loadDanmakuFonts, openMenu]);

  const persistProgress = useCallback((position?: number, total?: number, keepalive = false) => {
    if (requestedSourceVersion && originalSource.version() !== requestedSourceVersion) return;
    const video = videoRef.current;
    const absolutePosition = position ?? actionPosition.recovery(timeline.getSnapshot().position);
    if (!shouldPersistProgress(hasPlayedRef.current, absolutePosition)) return;
    // 修订时间在进度事件产生时固定（不是网络失败时）。
    const revision = Date.now();
    const ownPosition = Number.isFinite(absolutePosition) ? Math.max(0, absolutePosition) : 0;
    const payload = { bangumi_id: bangumiId, episode, file, episode_kind: episodeKind, position: furthestProgressPosition(ownPosition), duration: playbackDuration(metaDurationRef.current || total, video?.duration, sourceIsHlsRef.current), revision };
    if (keepalive) persistWatchKeepalive(progressAccountId, payload);
    else endpoints.saveWatchProgress(payload).catch(() => queueWatchEvent(progressAccountId, payload));
    // 本地乐观更新：EOS/自动跳集后选集列表立即反映“已看完”，
    // 不必等下一次全量拉取（也避开 PUT 与 GET 的提交竞态）。
    setWatchProgress((prev) => ({
      ...prev,
      [watchMediaKey(bangumiId, episode, file, episodeKind)]: {
        ...payload,
        completed: watchProgressCompleted(payload.position, payload.duration),
        updated_at: revision / 1000,
      },
    }));
    lastProgressSave.current = Date.now();
    progressPeersRef.current?.announce();
  }, [actionPosition, bangumiId, episode, episodeKind, file, furthestProgressPosition, originalSource, progressAccountId, requestedSourceVersion, setWatchProgress, timeline]);

  const attachHls = useCallback(async (url: string, signal: AbortSignal, attachment: AdaptiveAttachment) => {
    const video = videoRef.current;
    if (!video) throw new Error(playerNotReadyError());
    signal?.throwIfAborted();
    frameHold.begin(videoRef.current, resumeAt.current, true);
    sourceIsHlsRef.current = true; hlsRef.current?.destroy();
    hlsRecoveryControllerRef.current?.detach(); hlsRecoveryControllerRef.current = null;
    playerMetrics().record("hls_runtime", undefined, usesMuxedTranscodeRuntime(url, window.location.origin) ? "muxed-light" : "full");
    const runtimeLoadStarted = performance.now();
    const { default: Hls } = await abortable(loadHlsRuntime(url, window.location.origin), signal);
    signal?.throwIfAborted();
    playerMetrics().record("hls_runtime_ready", Math.round(performance.now() - runtimeLoadStarted));
    if (Hls.isSupported()) {
      const hls = createPlaybackHls(Hls, {
        url,
        origin: window.location.origin,
        startPosition: hlsStartupPosition(resumeAt.current, sourceStartRef.current), automatic: playbackModeRef.current === "auto",
        measuredRecipe: attachment.measuredRecipe,
        rateLimited: () => hlsRecoveryControllerRef.current?.giveUpRateLimit(),
      });
      hlsRef.current = hls;
      // 恢复控制器：init settle 与实例存活分离，播放期 fatal 的恢复
      // 定时器不再被 settled 拦截；稳定窗口内不重置预算。
      const recovery = new HlsRecoveryController({
        startLoad: () => hls.startLoad(),
        setRecovering: (recovering) => setConnectionState((state) => (state === "online" || recovering ? (recovering ? "recovering" : "online") : state)),
        onOfflinePause: () => setConnectionState("offline"),
        onGiveUp: (reason) => {
          playbackTerminalRef.current = true;
          // Quota/rate-limit/media give-ups are not retryable by tab focus.
          if (autoRetryableGiveUp(reason)) networkGiveUpAtRef.current = Date.now();
          hls.stopLoad(); video.pause(); setError(reason); setBufferNotice(null); setLoading(false); pollAbortRef.current?.abort();
        },
        record: (kind, value, detail) => playerMetrics().record(kind, value, detail),
      }, {
        isOnline: () => (typeof navigator !== "undefined" ? navigator.onLine : true),
        setTimer: (callback, delay) => window.setTimeout(callback, delay),
        clearTimer: (handle) => window.clearTimeout(handle),
      });
      hlsRecoveryControllerRef.current = recovery;
      const presentation = new PresentationWatchdog();
      const presentationTimer = window.setInterval(() => {
        if (hlsRef.current !== hls || recovery.isDetached) {
          window.clearInterval(presentationTimer);
          return;
        }
        const action = presentation.sample({
          now: Date.now(), time: video.currentTime,
          frames: video.getVideoPlaybackQuality?.().totalVideoFrames ?? null,
          eligible: document.visibilityState === "visible" && playbackIntentRef.current && !playbackTerminalRef.current && !recovery.isGivenUp && recovery.pendingRecoveryCount === 0
            && !video.paused && !video.seeking && !seekingRef.current && !video.ended
            && bufferGateTimerRef.current === null && !loadingRef.current
            && navigator.onLine && video.readyState >= 3 && videoBufferedAhead(video) >= 1,
        });
        if (action === "none") return;
        playerMetrics().record("presentation_recovery", video.currentTime, action);
        if (action === "nudge") {
          const target = presentationNudgeTarget(video.currentTime, video.buffered);
          if (target !== null) video.currentTime = target;
        } else if (action === "reattach") {
          recovery.notifyInterrupted();
          hls.once(Hls.Events.MEDIA_ATTACHED, () => {
            if (hlsRef.current === hls) setSubtitleTrackGeneration((generation) => generation + 1);
          });
          sourceLifecycle.preserve();
          hls.recoverMediaError();
        } else {
          playbackTerminalRef.current = true;
          recovery.detach();
          hls.stopLoad();
          video.pause();
          setLoading(false);
          setBufferNotice(null);
          setError(stallRecoveryFailedError());
        }
      }, 1_000);
      hls.on(Hls.Events.DESTROYING, () => window.clearInterval(presentationTimer));
      await new Promise<void>((resolve, reject) => {
        let initSettled = false;
        // 取消链：本次兼容播放被替代/卸载时 abort 桥接触发 finish。
        const onAbort = () => finish(new Error("attach aborted"));
        signal?.addEventListener("abort", onAbort);
        const finish = (reason?: Error) => {
          if (initSettled) return;
          initSettled = true;
          recovery.markInitSettled();
          signal?.removeEventListener("abort", onAbort);
          if (reason) {
            recovery.detach();
            if (hlsRecoveryControllerRef.current === recovery) hlsRecoveryControllerRef.current = null;
            if (hlsRef.current === hls) hlsRef.current = null;
            hls.destroy();
            reject(reason);
          }
          else resolve();
        };
        hlsStableResetRef.current = () => {
          const result = recovery.notifyFragmentBuffered();
          if (result === "episode-ended") setConnectionState((state) => (state === "recovering" ? "online" : state));
        };
        hls.on(Hls.Events.MANIFEST_PARSED, () => {
          // The full engine clears native cues on MANIFEST_LOADING. Remount
          // our sidecar only after that reset; readyState=LOADED alone cannot restore cues.
          if (hlsRef.current === hls) setSubtitleTrackGeneration((generation) => generation + 1);
          playerMetrics().record("levels", hls.levels?.length || 1, `capping=${hls.autoLevelCapping ?? "none"}`);
          finish();
        });
        connectAdaptiveHls(hls, Hls.Events, adaptiveQuality, {
          attachment, manifestUrl: url, startPosition: hlsStartupPosition(resumeAt.current, sourceStartRef.current),
          isCurrent: () => hlsRef.current === hls && !recovery.isDetached && !signal.aborted
            && attachment.attempt === transcodeAttemptRef.current,
          onBuffered: () => { if (bufferGateTimerRef.current !== null) bufferGateEvaluateRef.current?.(); },
        });
        hls.on(Hls.Events.ERROR, (_event, data) => {
          if (hlsRef.current !== hls || recovery.isDetached) return;
          const terminalHttp = readMediaHttpError(data.networkDetails);
          const kind = terminalHttp.headers["X-AB-Error"] === "source-changed" ? "source-changed" : classifyRecoveryKind(
            data, Hls.ErrorTypes, typeof navigator !== "undefined" ? navigator.onLine : true,
          );
          const terminalError = kind === "auth" || kind === "forbidden" || kind === "source-changed" || terminalHttp.bodyText.includes("quota-exhausted") || terminalHttp.bodyText.includes("今日流量额度已用完");
          if (terminalError) { playbackTerminalRef.current = true; recovery.markInitSettled(); hls.stopLoad(); video.pause(); }
          if (!data.fatal && !terminalError) {
            playerMetrics().record("hls_nonfatal", undefined, String(data.details || ""));
            return;
          }
          playerMetrics().record("hls_fatal", undefined, `${kind}:${data.details || data.type || ""}`);
          // hls.js 1.6: 错误详情在 data.response（{url,data,code}），
          // 网络层细节（含响应头）在 data.networkDetails；响应体文本是
          // 服务端错误码协议的载体（[AB-ERROR:...] 前缀）。
          const response = (data as unknown as { response?: { headers?: unknown; data?: unknown }; networkDetails?: unknown }).response;
          const outcome = recovery.handleFatal(kind, String(data.details || kind), {
            headers: response?.headers ?? terminalHttp.headers,
            bodyText: typeof response?.data === "string" ? response.data : terminalHttp.bodyText,
          });
          if (outcome.action === "quota-exhausted") {
            setError("今日流量额度已用完，请联系管理员调整额度");
            if (!initSettled) finish(new Error("今日流量额度已用完，请联系管理员调整额度"));
            return;
          }
          if (outcome.action.startsWith("give-up-retry-after")) {
            setError(rateLimitGiveUpError());
            return;
          }
          if (!outcome.handled) {
            finish(new Error(kind === "offline" ? offlinePausedError() : segmentLoadFailedError(data.details || data.type)));
            return;
          }
          if (kind === "missing") {
            // 分段 404 通常是转码前沿尚未产出：等产出（控制器已调度 startLoad）。
            setError("");
            setTranscodeCatchingUp(true);
            return;
          }
          if (kind === "auth" || kind === "forbidden" || kind === "source-changed") {
            const message = kind === "auth" ? authExpiredError()
              : kind === "forbidden" ? forbiddenPlaybackError() : sourceChangedError();
            if (!initSettled) finish(new Error(message));
            setError(message);
            return;
          }
          if (kind === "quota") {
            setError("今日流量额度已用完，请联系管理员调整额度");
            return;
          }
          if (kind === "media" && outcome.action === "recover-media-error") {
            sourceLifecycle.preserve();
            hls.recoverMediaError();
            return;
          }
          if (kind === "media") {
            setError(playbackMediaError());
            return;
          }
          if (kind === "rate-limited" || kind === "network" || kind === "unknown" || kind === "offline") {
            return; // 控制器已安排恢复/暂停。
          }
          setError(streamInterruptedError());
        });
        hls.loadSource(url);
        hls.attachMedia(video);
      });
    } else {
      try {
        await attachNativeHls(video, url, 30_000, signal);
      } catch (error) {
        if (signal?.aborted) clearAbortedNativeSource(video, url);
        throw error;
      }
      signal?.throwIfAborted();
    }
  }, [frameHold, adaptiveQuality, bufferGateEvaluateRef, bufferGateTimerRef, setBufferNotice, setTranscodeCatchingUp, sourceLifecycle]);

  const stopTranscode = useCallback((lease: ActiveTranscode | null, keepalive = false) => {
    if (lease) playerMetrics().record("lease_stop", undefined, lease.key.slice(0, 8));
    sendTranscodeStop(lease, keepalive);
  }, []);

  const hardwareStatus = useCallback((status: TranscodeStatus, lease: ActiveTranscode, attempt: number, generation = hardwareRecoveryRef.current.generation) =>
    hardwareRecoveryRef.current.handle(status, lease, attempt, {
      current: () => ({ lease: activeTranscodeRef.current, attempt: transcodeAttemptRef.current,
        intent: playbackIntentRef.current, terminal: playbackTerminalRef.current, preparing: loadingRef.current, seeking: seekingRef.current,
        ended: !videoRef.current || videoRef.current.ended, hostPaused: guestPlaybackHeld(roomRoleRef.current, roomHostStateRef.current) }),
      release: lease => { activeTranscodeRef.current = null; stopTranscode(lease); },
      prepare: signal => compatiblePlaybackRef.current(recoveryPlaybackPosition(), qualityRef.current,
        subtitleRenderMode === "burn" ? subtitleId : null, activeProfileRef.current,
        undefined, originalPackagingRef.current.selected(watchMediaKey(bangumiId, episode, file, episodeKind)) ? "original-hls" : undefined, undefined, { signal, failedKey: lease.key }),
      failed: reason => { setError(reason instanceof Error ? reason : String(reason)); setLoading(false); },
    }, generation), [bangumiId, episode, episodeKind, file, recoveryPlaybackPosition, stopTranscode, subtitleId, subtitleRenderMode]);
  const { onLeaseLost, onMediaEnded } = useWatchTranscodeLeaseHealth(startupIdentity, {
    video: () => videoRef.current, lease: () => activeTranscodeRef.current, attempt: () => transcodeAttemptRef.current,
    isHls: () => sourceIsHlsRef.current, sourceStart: () => sourceStartRef.current, frontier: () => transcodedUntilRef.current,
    metaDuration: () => metaDurationRef.current, stateDuration: () => duration,
    intent: () => playbackIntentRef.current, loading: () => loadingRef.current, seeking: () => seekingRef.current,
    terminal: () => playbackTerminalRef.current, guest: () => roomRoleRef.current === "guest",
    hostPaused: () => guestPlaybackHeld(roomRoleRef.current, roomHostStateRef.current),
    position: recoveryPlaybackPosition, record: (kind, value, detail) => playerMetrics().record(kind, value, detail),
    updateIntent: updatePlaybackIntent, setPlaying, setError: (reason) => setError(reason instanceof Error ? reason : String(reason)), setLoading,
    confirmPosition: value => actionPosition.confirm(value), persistProgress, finishEpisode,
    recover: position => compatiblePlaybackRef.current(position),
  });
  useWatchTranscodeHeartbeat({
    lease: () => activeTranscodeRef.current, attempt: () => transcodeAttemptRef.current,
    generation: () => hardwareRecoveryRef.current.generation,
    position: () => sourceStartRef.current + (videoRef.current?.currentTime || 0),
    frontier: value => { transcodedUntilRef.current = value; }, caughtUp: () => setTranscodeCatchingUp(false),
    hardwareStatus, leaseLost: onLeaseLost, visible: () => recoverStalledTranscodeRef.current(true),
    cancelRecovery: () => hardwareRecoveryRef.current.cancel(),
  });

  const scheduleBufferedAutoplayRef = useRef(scheduleBufferedAutoplay);
  useEffect(() => { scheduleBufferedAutoplayRef.current = scheduleBufferedAutoplay; }, [scheduleBufferedAutoplay]);

  /** 自动/省流量模式下的默认转码档位；原画/手动返回 null（走原路径）。 */
  const defaultProfileForMode = useCallback((): string | null => {
    const mode = playbackModeRef.current;
    if (mode === "manual" || mode === "original") return null;
    if (activeProfileRef.current) return activeProfileRef.current;
    if (mode === "auto" && meta?.playback_profiles?.multi_variant_available) {
      // 多档 master 试点可用：请求 auto，让 hls.js ABR 在有界档位间选择；
      // 起播层级由 attachHls 的保守 startLevel 保证。
      return "auto";
    }
    return startupProfile(mode, Number(meta?.file.height || 0), false, null, readNetworkHint());
  }, [meta]);

  // 兼容提示只预读本集启动数据，正式流程独占启动写入。两个流程共享
  // GET 快照，不再向相同租约同时 POST start；字幕、断点、档位先锁定。
  const speculativeAbortRef = useRef<AbortController | null>(null);
  const cancelSpeculativeReads = useCallback(() => {
    speculativeAbortRef.current?.abort();
    speculativeAbortRef.current = null;
  }, []);
  const bangumiIdRef = useRef(bangumiId);
  useEffect(() => {
    bangumiIdRef.current = bangumiId;
  }, [bangumiId]);
  const { consume: consumeStartupReads, readPosition: readStartupPosition, beforePrepare: authorizeStartupPosition } = useWatchStartupReads<VideoMeta, SubtitleItem>({
    identity: startupIdentity, account: progressAccountId, bangumiId, episode, file, kind: episodeKind, progressKey, peerPosition, sourceVersion: requestedSourceVersion,
  });
  useEffect(() => {
    if (playbackTerminalRef.current || requestedRoomId) return;
    let compatHinted = false;
    try { compatHinted = localStorage.getItem(`aniplayer:compat-hint:${bangumiId}`) === "1"; } catch { /* storage unavailable */ }
    if (!compatHinted) return;
    const controller = new AbortController();
    speculativeAbortRef.current = controller;
    const reads = consumeStartupReads(controller.signal);
    void Promise.allSettled([reads.metadata, reads.progress, reads.subtitles]);
    return () => {
      if (speculativeAbortRef.current === controller) speculativeAbortRef.current = null;
      controller.abort();
    };
  }, [bangumiId, consumeStartupReads, requestedRoomId]);

  const compatiblePlayback = useCallback(
    async (
      startTime = 0,
      targetQuality = quality,
      burnSubtitle = subtitleRenderMode === "burn" ? subtitleId : null,
      profileOverride?: string | null,
      replaceKeys?: string[],
      packaging?: 'original-hls',
      packagingSourceHeight?: number,
      softwareRecovery?: { signal: AbortSignal; failedKey: string },
      prepared?: PreparedQualityHandoff,
      coordinationSignal?: AbortSignal,
      authoritativePosition?: boolean,
    ) => {
      coordinationSignal?.throwIfAborted();
      if (prepared && prepared.sourceVersion !== originalSource.version()) {
        stopTranscode({ key: prepared.status.key, clientId: prepared.session.clientId });
        return false;
      }
      if (clientTranscode.active()) frameHold.begin(videoRef.current, startTime, true);
      clientTranscode.close();
      playbackSeekOwnerRef.current?.sourceChanging();
      if (playbackTerminalRef.current) {
        if (prepared) stopTranscode({ key: prepared.status.key, clientId: prepared.session.clientId });
        return false;
      }
      const attempt = transcodeAttemptRef.current + 1;
      transcodeAttemptRef.current = attempt;
      const preparationGeneration = hardwareRecoveryRef.current.generation;
      newestStartedLeaseKeyRef.current = null;
      networkGiveUpAtRef.current = 0;
      cancelBufferedAutoplay();
      // 稳定租约身份：一个页面挂载期不变。服务端以 (key, client_id)
      // 记录持有者，切档/满槽替换都以此身份释放自己的旧占用。
      const leaseSession = prepared?.session ?? leaseSessionRef.current;
      let startedLease: ActiveTranscode | null = prepared ? { key: prepared.status.key, clientId: leaseSession.clientId } : null;
      const audio = playbackAudio.read(startupIdentity);
      const audioStream = audio?.track.stream_index;
      const requestedPackaging = audio?.canCopy && playbackModeRef.current === "original" ? "original-hls" : packaging;
      if (audio && !audio.canCopy) originalPackagingRef.current.clear();
      const effectivePackaging = prepared || (audio && !audio.canCopy) ? undefined : originalPackagingRef.current.select({
        media: watchMediaKey(bangumiId, episode, file, episodeKind), requested: requestedPackaging,
        profile: profileOverride, burn: burnSubtitle, height: targetQuality, sourceHeight: packagingSourceHeight ?? meta?.file.height,
      });
      const effectiveProfile = effectivePackaging ? null : profileOverride !== undefined ? profileOverride : defaultProfileForMode();
      const replaceWith = replaceKeys && replaceKeys.length > 0
        ? replaceKeys
        : replaceKeysFor(activeTranscodeRef.current, leaseSession);
      const video = videoRef.current;
      actionPosition.begin(boundedPlaybackPosition(startTime, metaDurationRef.current, 1));
      video?.pause();
      loadingRef.current = true;
      setLoading(true);
      setError("");
      setTranscodeCatchingUp(false);
      transcodedUntilRef.current = 0;
      const body = leaseSession.buildStartBody({
        bangumiId,
        episode,
        file,
        episodeKind,
        sourceVersion: originalSource.version() ?? requestedSourceVersion,
        startTime: boundedPlaybackPosition(startTime, metaDurationRef.current, 1),
        burnSubtitleId: burnSubtitle,
        audioStream,
        profileId: effectiveProfile,
        qualityHeight: targetQuality,
        replaceKeys: replaceWith,
        packaging: effectivePackaging,
      });
      if (softwareRecovery) body.software_decode = true;
      // 请求过程的墙钟预算与取消：seek/换集/离开页面 abort 挂起请求。
      const abortController = new AbortController();
      const cancelRecovery = () => abortController.abort();
      softwareRecovery?.signal.addEventListener("abort", cancelRecovery, { once: true });
      coordinationSignal?.addEventListener("abort", cancelRecovery, { once: true });
      if (softwareRecovery?.signal.aborted || coordinationSignal?.aborted) abortController.abort();
      pollAbortRef.current?.abort();
      pollAbortRef.current = abortController;
      const deadline = Date.now() + TRANSCODE_PREPARE_DEADLINE_MS;
      // 主动截止：挂起的 start/status 请求本身超时也会被 abort，
      // 而不是只靠轮询间的 deadline 检查。
      const deadlineGuard = armPrepareDeadline(abortController, TRANSCODE_PREPARE_DEADLINE_MS,
        (elapsed) => playerMetrics().record("prepare_deadline_fired", elapsed, `attempt=${attempt}`));
      const attemptCanceled = () => attempt !== transcodeAttemptRef.current || abortController.signal.aborted;
      try {
        if (authoritativePosition || coordinationSignal) authoritativeStartRef.current = true;
        if (!prepared) startTime = await authorizeStartupPosition(Number(body.start_time), Boolean(video?.getAttribute("src") || activeTranscodeRef.current || authoritativeStartRef.current), abortController.signal);
        if (attemptCanceled()) return false;
        body.start_time = startTime;
        actionPosition.begin(startTime);
        if (video && playbackModeRef.current === "original" && audioStream === undefined && !prepared && !burnSubtitle && !effectiveProfile
          && !softwareRecovery && !roomIdRef.current && !roomRoleRef.current
          && await clientTranscode.try(startupIdentity, {
            video, url: originalSource.url(), start: startTime, duration: metaDurationRef.current, signal: abortController.signal,
            intendsPlayback: () => playbackIntentRef.current,
            attach: url => {
              abortController.signal.throwIfAborted();
              hlsRecoveryControllerRef.current?.detach(); hlsRecoveryControllerRef.current = null;
              frameHold.begin(videoRef.current, startTime, true); hlsRef.current?.destroy(); hlsRef.current = null;
              sourceStartRef.current = startTime; setSourceStartTime(startTime);
              sourceIsHlsRef.current = false; resumeAt.current = startTime;
              video.preload = "auto"; video.src = url;
            },
            failed: reason => {
              clientTranscode.reject(startupIdentity);
              if (attemptCanceled()) return;
              playerMetrics().record("client_transcode_fallback", undefined, reason instanceof Error ? reason.message : undefined);
              void compatiblePlaybackRef.current(recoveryPlaybackPosition()).catch(reason => {
                setError(reason instanceof Error ? reason : String(reason)); setLoading(false);
              });
            },
          })) {
          stopTranscode(activeTranscodeRef.current); activeTranscodeRef.current = null;
          setProfileSelection(null); setLoading(false);
          pollAbortRef.current = null;
          playbackAudio.activate(startupIdentity, undefined);
          playerMetrics().record("client_transcode");
          scheduleBufferedAutoplayRef.current("first-play");
          completeInitialSource();
          return true;
        }
        if (attemptCanceled()) return false;
        void preloadMuxedHlsRuntime().catch(() => undefined);
        const status = prepared?.status ?? await prepareTranscode({ body, signal: abortController.signal, deadline, startTime,
          recoveryAllowed: () => preparationGeneration === hardwareRecoveryRef.current.generation,
          playbackRate: video?.playbackRate, failedHardwareKey: softwareRecovery?.failedKey, canceled: attemptCanceled, stop: stopTranscode,
          lateStarted: status => reconcileLateTranscodeLease({
            lease: { key: status.key, clientId: leaseSession.clientId }, attempt,
            currentAttempt: transcodeAttemptRef.current, activeKey: activeTranscodeRef.current?.key ?? null,
            newestKey: newestStartedLeaseKeyRef.current,
            preparing: Boolean(pollAbortRef.current && !pollAbortRef.current.signal.aborted),
            disposed: leaseOwnerDisposedRef.current, deferred: deferredLeaseStopsRef.current, stop: stopTranscode,
          }),
          started: status => {
            startedLease = { key: status.key, clientId: leaseSession.clientId };
            const oldLease = activeTranscodeRef.current;
            if (coordinationSignal && status.status === "queued" && oldLease && oldLease.key !== status.key) {
              activeTranscodeRef.current = null;
              stopTranscode(oldLease);
            }
            cancelSpeculativeReads();
            if (attempt === transcodeAttemptRef.current) {
              newestStartedLeaseKeyRef.current = status.key;
              for (const [key, lease] of deferredLeaseStopsRef.current) {
                if (key !== status.key && key !== activeTranscodeRef.current?.key) stopTranscode(lease);
              }
              deferredLeaseStopsRef.current.clear();
            }
          },
        });
        if (!status) { setLoading(false); return false; }
        startedLease = { key: status.key, clientId: leaseSession.clientId };
        if (attemptCanceled()) {
          if (activeTranscodeRef.current === startedLease) activeTranscodeRef.current = null;
          if (prepared || decideStopOnSupersede({ attempt, currentAttempt: transcodeAttemptRef.current, startedLeaseKey: startedLease.key, activeLeaseKey: activeTranscodeRef.current?.key ?? null, newestStartedLeaseKey: newestStartedLeaseKeyRef.current })) {
            stopTranscode(startedLease);
          }
          return false;
        }
        if (status.source?.audio_stream !== audioStream) throw new Error(audioTrackUnavailableError());
        if (!status.ready || !status.playlist_url) throw new Error(status.error || compatNotReadyError());
        const actualStart = Number(status.source?.start_time ?? startTime ?? 0);
        sourceStartRef.current = actualStart;
        setSourceStartTime(actualStart);
        lastSourceStartAtRef.current = Date.now();
        playerMetrics().record("source_start", actualStart, `lease=${status.key.slice(0, 8)}`);
        // 记录兼容档提示：下次进入同一作品时投机预启动转码。
        try { if (!effectivePackaging) localStorage.setItem(`aniplayer:compat-hint:${bangumiIdRef.current}`, "1"); } catch { /* 忽略 */ }
        resumeAt.current = transcodeStartupPosition(status, startTime);
        actionPosition.begin(resumeAt.current);
        transcodedUntilRef.current = Number(status.transcoded_until || 0);
        // Adopt the whole source length before loadedmetadata can fire. The
        // startup metadata request may have failed while this retry succeeds.
        metaDurationRef.current = playbackDuration(status.source?.duration, status.duration, false) || metaDurationRef.current;
        setDuration(metaDurationRef.current);
        // 截止时间覆盖清单加载与媒体附着（attachHls 响应同一取消信号）。
        const attachment = transcodeAttachment({ requestedProfile: effectiveProfile, quality: status.quality,
          sourceHeight: Number(meta?.file.height || 0), attempt });
        await attachHls(status.playlist_url, abortController.signal, attachment);
        deadlineGuard.dispose();
        if (attemptCanceled()) {
          if (prepared || decideStopOnSupersede({ attempt, currentAttempt: transcodeAttemptRef.current, startedLeaseKey: startedLease.key, activeLeaseKey: activeTranscodeRef.current?.key ?? null, newestStartedLeaseKey: newestStartedLeaseKeyRef.current })) {
            stopTranscode(startedLease);
          }
          return false;
        }
        const previous = activeTranscodeRef.current;
        observeTranscodeProgress(startedLease, status);
        activeTranscodeRef.current = startedLease;
        playbackAudio.activate(startupIdentity, audioStream);
        if (prepared) leaseSessionRef.current = leaseSession;
        // 同 key 重复注册幂等（无 stop）；不同 key 释放本身份在旧 key
        // 上的持有——服务端确认无其他观众共享才真正停止进程。
        const toRelease = prepared && previous?.clientId !== startedLease.clientId ? previous : leaseSession.leaseToRelease(previous, startedLease);
        if (toRelease) stopTranscode(toRelease);
        if (attachment.profileId !== effectiveProfile) playerMetrics().record("profile_server_fallback", undefined, `${effectiveProfile} -> ${attachment.profileId}`);
        if (attachment.profileId) setProfileSelection(attachment.profileId);
        else if (!status.quality?.profile) setProfileSelection(null);
        setLoading(false);
        // Attachment and lease ownership are now settled. Release the prepare
        // guard before evaluating, so a ready source does not pay a 500ms poll.
        if (pollAbortRef.current === abortController) pollAbortRef.current = null;
        // 缓冲门槛统一入口：不直接 play()，由 gate 决定何时恢复。
        scheduleBufferedAutoplayRef.current("first-play");
        completeInitialSource();
        if ((status as unknown as { replaced_keys?: string[] }).replaced_keys?.length) {
          playerMetrics().record("slot_replaced", (status as unknown as { replaced_keys: string[] }).replaced_keys.length);
        }
        return true;
      } catch (reason) {
        deadlineGuard.dispose();
        if (startedLease) {
          if (activeTranscodeRef.current === startedLease) activeTranscodeRef.current = null;
          // 统一决策（审查五.5）：被更新 attempt 取代（含同 key 竞态）时
          // 不发 stop；不同 key 的独占租约由 A 停止，不泄漏。
          if (prepared || decideStopOnSupersede({ attempt, currentAttempt: transcodeAttemptRef.current, startedLeaseKey: startedLease.key, activeLeaseKey: activeTranscodeRef.current?.key ?? null, newestStartedLeaseKey: newestStartedLeaseKeyRef.current })) {
            stopTranscode(startedLease);
          }
        }
        if (attempt !== transcodeAttemptRef.current) {
          if (!prepared && startedLease && !newestStartedLeaseKeyRef.current) deferredLeaseStopsRef.current.set(startedLease.key, startedLease);
          return false;
        }
        const statusCode = (reason as { status?: number })?.status;
        if (statusCode === 401 || statusCode === 403 || String(reason).includes("quota-exhausted") || String(reason).includes("今日流量额度已用完") || Date.now() >= deadline) playbackTerminalRef.current = true;
        throw reason;
      } finally {
        softwareRecovery?.signal.removeEventListener("abort", cancelRecovery);
        coordinationSignal?.removeEventListener("abort", cancelRecovery);
        if ((softwareRecovery?.signal.aborted || coordinationSignal?.aborted) && attempt === transcodeAttemptRef.current) setLoading(false);
        deadlineGuard.dispose();
        if (pollAbortRef.current === abortController) pollAbortRef.current = null;
        if (attempt === transcodeAttemptRef.current) {
          for (const [key, lease] of deferredLeaseStopsRef.current) {
            if (key !== activeTranscodeRef.current?.key) stopTranscode(lease);
          }
          deferredLeaseStopsRef.current.clear();
        }
      }
    },
    [actionPosition, attachHls, authorizeStartupPosition, bangumiId, cancelBufferedAutoplay, cancelSpeculativeReads, clientTranscode, completeInitialSource, defaultProfileForMode, originalSource, episode, episodeKind, file, frameHold, meta, playbackAudio, quality, recoveryPlaybackPosition, requestedSourceVersion, setProfileSelection, startupIdentity, stopTranscode, subtitleId, subtitleRenderMode, setTranscodeCatchingUp],
  );


  useEffect(() => {
    compatiblePlaybackRef.current = compatiblePlayback;
  }, [compatiblePlayback]);

  const { change: switchToProfile, notice: downgradeNotice } = useWatchProfileChange({
    read: () => ({ activeProfileId: activeProfileRef.current, position: recoveryPlaybackPosition(),
      intent: playbackIntentRef.current || Boolean(videoRef.current && !videoRef.current.paused) }),
    select: setProfileSelection, coolUntil: (at) => { downgradeCooldownUntilRef.current = at; },
    clearStalls: () => stallWindowRef.current.reset(),
    record: (id, reason) => playerMetrics().record("profile_switch", undefined, `${reason || "手动"} -> ${id}`),
    intent: updatePlaybackIntent,
    prepare: (position, profile) => compatiblePlaybackRef.current(position, undefined, undefined, profile),
    fail: (message) => { setError(message); setLoading(false); },
  });

  useEffect(() => {
    switchToProfileRef.current = switchToProfile;
  }, [switchToProfile]);

  // ── 离线/恢复：断网提示 + 联网后补写进度并尝试推进播放 ───────
  useEffect(() => {
    const goOffline = () => {
      offlineSinceRef.current = Date.now();
      setConnectionState("offline");
      playerMetrics().record("offline");
      hlsRecoveryControllerRef.current?.handleFatal("offline", "browser-offline");
    };
    const goOnline = () => {
      playerMetrics().record("online", Date.now() - (offlineSinceRef.current || Date.now()));
      offlineSinceRef.current = 0;
      setConnectionState((state) => (state === "offline" ? "recovering" : state));
      // 离线期间的进度按修订补写；服务端较新的记录不会被覆盖。
      void flushOfflineProgress();
      // 原生媒体遇到网络错误后需重新打开资源，保留绝对进度与播放意图。
      const directVideo = videoRef.current;
      if (!activeTranscodeRef.current && !hlsRef.current && directVideo?.error?.code === MediaError.MEDIA_ERR_NETWORK && playbackIntentRef.current) {
        resumeAt.current = recoveryPlaybackPosition();
        actionPosition.begin(resumeAt.current);
        directVideo.load();
      }
      // online 只触发一次恢复尝试；真正恢复成功由后续请求/播放确认。
      recoverStalledTranscodeRef.current();
      hlsRecoveryControllerRef.current?.notifyOnline();
      // 恢复播放走统一缓冲门槛（recover phase），不再直接 play。
      if (playbackIntentRef.current) {
        scheduleBufferedAutoplayRef.current("recover");
      }
    };
    if (typeof navigator !== "undefined" && !navigator.onLine) goOffline();
    window.addEventListener("offline", goOffline);
    window.addEventListener("online", goOnline);
    return () => {
      window.removeEventListener("offline", goOffline);
      window.removeEventListener("online", goOnline);
    };
  }, [actionPosition, flushOfflineProgress, recoveryPlaybackPosition]);

  // 字幕选择(菜单与 AI 字幕完成后自动挂载共用): burn 重建转码, 离开 burn 恢复直连。
  const handleSubtitleSelect = async (id: string | null, renderMode: PlayerSubtitleRenderMode) => {
    subtitleUserSelectedRef.current = true;
    subtitleSelectionRef.current = { id, renderMode };
    const previousRenderMode = subtitleRenderMode;
    const position = currentPlaybackPosition();
    setSubtitleId(id);
    setSubtitleRenderMode(renderMode);
    setOpenMenu(null);
    if ((id && renderMode === "burn") || (previousRenderMode === "burn" && playbackAudio.read(startupIdentity))) {
      updatePlaybackIntent(playbackIntentRef.current || Boolean(videoRef.current && !videoRef.current.paused));
      try {
        await compatiblePlayback(position, quality, renderMode === "burn" ? id : null);
      } catch (reason) {
        setError(reason instanceof Error ? reason : String(reason));
        setLoading(false);
      }
    } else if (previousRenderMode === "burn") {
      frameHold.begin(videoRef.current, position, true); playbackSeekOwnerRef.current?.sourceChanging();
      activeTranscodeRef.current = releaseBurnSubtitleLease(activeTranscodeRef.current, stopTranscode);
      const video = videoRef.current;
      if (video) {
        hlsRef.current?.destroy();
        hlsRef.current = null;
        sourceStartRef.current = 0;
        sourceIsHlsRef.current = false;
        setSourceStartTime(0);
        resumeAt.current = position;
        actionPosition.begin(position);
        loadingRef.current = true;
        setLoading(true);
        video.src = originalSource.url();
      }
    }
  };

  const [aiSubtitleOpen, setAiSubtitleOpen] = useState(false);
  const canAiSubtitle = user.is_admin || user.permissions.includes("subtitle.ai_generate");
  const [hardsubOpen, setHardsubOpen] = useState(false);
  const canHardsub = user.is_admin || user.permissions.includes("subtitle.hardsub_generate");
  // AI 字幕就绪: 刷新字幕列表; 用户未手动选过字幕时自动挂载新生成的双语字幕。
  const handleAiSubtitleReady = async (subtitleId: string | null) => {
    const items = await refreshSubtitleCatalog();
    if (!subtitleId || subtitleUserSelectedRef.current) return;
    const item = items.find((entry) => entry.id === subtitleId);
    if (item) await handleSubtitleSelect(item.id, normalizeSubtitleRenderMode(item.render_mode));
  };

  const handleSubtitleTrackError = useSubtitleFallback({
    identity: startupIdentity, selected: subtitleId, mode: subtitleRenderMode, items: subtitleItems,
    catalogLoading: subtitleCatalogLoading,
    setLoading: setSubtitleLoading, setError: setSubtitleError, setSelected: setSubtitleId, setMode: setSubtitleRenderMode,
  });

  // 断网恢复的退避重试：1/2/4/8 秒，最多 4 次；恢复播放后重置。
  const recoveryRetryTimerRef = useRef<number | null>(null);
  const recoveryRetryCountRef = useRef(0);
  const scheduleRecoveryRetry = useCallback(() => {
    if (recoveryRetryTimerRef.current !== null || (playbackTerminalRef.current || hlsRecoveryControllerRef.current?.isGivenUp)) return;
    if (recoveryRetryCountRef.current >= 4) return;
    if (typeof navigator !== "undefined" && !navigator.onLine) return;
    const delay = 1_000 * 2 ** recoveryRetryCountRef.current;
    recoveryRetryCountRef.current += 1;
    playerMetrics().record("recovery_retry", recoveryRetryCountRef.current);
    recoveryRetryTimerRef.current = window.setTimeout(() => {
      recoveryRetryTimerRef.current = null;
      const current = videoRef.current;
      if (current?.error?.code === MediaError.MEDIA_ERR_NETWORK && !hlsRef.current && !activeTranscodeRef.current && playbackIntentRef.current) {
        resumeAt.current = recoveryPlaybackPosition();
        actionPosition.begin(resumeAt.current);
        current.load();
      }
      if (current && playbackIntentRef.current && current.paused && !loadingRef.current) {
        scheduleBufferedAutoplayRef.current("recover");
      }
      recoverStalledTranscodeRef.current();
    }, delay);
  }, [actionPosition, recoveryPlaybackPosition]);
  const scheduleRecoveryRetryRef = useRef(scheduleRecoveryRetry);
  useEffect(() => {
    scheduleRecoveryRetryRef.current = scheduleRecoveryRetry;
  }, [scheduleRecoveryRetry]);

  const { recover: recoverStalledTranscode, cancel: cancelTranscodeStatus } = useWatchTranscodeRecovery({
    identity: startupIdentity, lease: () => activeTranscodeRef.current,
    video: () => videoRef.current, loading: () => loadingRef.current,
    terminal: () => playbackTerminalRef.current || Boolean(hlsRecoveryControllerRef.current?.isGivenUp),
    retryableGiveUp: () => networkGiveUpAtRef.current > 0,
    resetGiveUp: () => { networkGiveUpAtRef.current = 0; playbackTerminalRef.current = false; hlsRecoveryControllerRef.current?.userRetry(); },
    intent: () => playbackIntentRef.current, updateIntent: updatePlaybackIntent,
    attempt: () => transcodeAttemptRef.current, generation: () => hardwareRecoveryRef.current.generation,
    hardwareStatus, publish: (lease, status) => { const frontier = observeTranscodeProgress(lease, status); if (frontier > 0) transcodedUntilRef.current = frontier; return frontier; },
    position: recoveryPlaybackPosition,
    rebuild: () => compatiblePlaybackRef.current(recoveryPlaybackPosition(), quality, subtitleRenderMode === "burn" ? subtitleId : null),
    retry: () => scheduleRecoveryRetryRef.current(),
    failed: reason => { setError(reason instanceof Error ? reason : String(reason)); setLoading(false); },
    hls: () => Boolean(hlsRef.current), recovery: () => hlsRecoveryControllerRef.current,
  });

  useEffect(() => {
    recoverStalledTranscodeRef.current = recoverStalledTranscode;
  }, [recoverStalledTranscode]);

  useEffect(() => {
    let canceled = false;
    playbackTerminalRef.current = false;
    guestStartupGateRef.current.reset();
    guestCorrectionWindowRef.current.reset();
    guestHostBufferGraceRef.current.reset();
    guestSeekIntentRef.current.reset();
    // The host position and queued correction belong to the outgoing media.
    // A new room message will supply authority for this episode.
    roomHostStateRef.current = null;
    guestDirectStallRef.current.reset();
    guestLocallyStarvedRef.current = false;
    const switchHandoff = sourceSwitchHandoffRef.current.consume(bangumiId, episode, episodeKind, file);
    authoritativeStartRef.current = Boolean(switchHandoff);
    let compatibilityStarted = false;
    let sourceRedirected = false;
    const playbackVideo = videoRef.current;
    const startupController = new AbortController();
    const startupReads = consumeStartupReads(startupController.signal, (stage, status, timings) => {
      playerMetrics().record(`startup_${stage}_${status}`);
      playerMetrics().recordRequestTimings(stage, timings);
    });
    roomStartupUntilRef.current = requestedRoomId && autoplayRequested ? performance.now() + 2500 : 0;
    dismissEpisodeEnd();
    resetDetachedVideoSource(playbackVideo);
    originalSource.bind();
    updatePlaybackIntent(switchHandoff ? switchHandoff.autoplay : autoplayRequested);
    playerMetrics().beginSession(window.location.href);
    sessionStartRef.current = playerMetrics().sessionStartedAt;
    sourceStartRef.current = 0; setSourceStartTime(0);
    const heldPosition = switchHandoff ? switchHandoff.position : 0;
    resumeAt.current = heldPosition; actionPosition.begin(heldPosition);
    loadingRef.current = true; hasPlayedRef.current = false;
    sourcePlaybackRef.current.reset(); lastLocalProgressBucket.current = null;
    if (!switchHandoff) metaDurationRef.current = 0;
    sourceIsHlsRef.current = false;
    if (!switchHandoff) adaptiveQuality.reset(); // 同集换源保留已测网络吞吐，减少盲探卡顿。
    stallWindowRef.current.reset(); downgradeCooldownUntilRef.current = 0; firstFrameAtRef.current = 0;
    setProfileSelection(null); newestStartedLeaseKeyRef.current = null; originalPackagingRef.current.clear();
    cancelTranscodeStatus(); pollAbortRef.current?.abort(); pollAbortRef.current = null;
    hlsRecoveryControllerRef.current?.detach(); hlsRecoveryControllerRef.current = null; cancelBufferedAutoplay();
    if (switchHandoff) timeline.update(heldPosition, switchHandoff.duration || metaDurationRef.current);
    else { timeline.update(0, 0); setDuration(0); setMeta(null); }
    setError(""); setOpenMenu(null); setLoading(true); setPlaying(false);
    subtitleUserSelectedRef.current = false;
    subtitleSelectionRef.current = { id: null, renderMode: "track" };
    setSubtitleId(null);
    setSubtitleRenderMode("track");
    setSubtitleOffset(0);
    const startupCatalog = beginSubtitleStartup();
    // 字幕目录允许失败/超时，但不无限等待（1.2 秒后先行开播）。
    let subtitleTimedOut = false;
    let resolvedSubtitles: SubtitleItem[] | null = null;
    playerMetrics().record("subtitle_catalog_request", undefined, "startup");
    const subtitleFetch = startupReads.subtitles
      .then((rawItems) => {
        const items = normalizeSubtitleCandidates(rawItems);
        resolvedSubtitles = items;
        if (!canceled && subtitleTimedOut) {
          // Late soft tracks may attach; explicit user choices stay unchanged.
          // 晚到的烧录字幕用软挂即时显示；目录刷新超越后不再默认选择旧项。
          const selection = startupCatalog.late(items, subtitleUserSelectedRef.current);
          if (selection) {
            setSubtitleId((current) => current ?? selection.item.id);
            playerMetrics().record("subtitle_late_attach", undefined, selection.renderMode);
          }
        }
        return { items, error: "" };
      });
    const subtitleRequest = boundedStartupSubtitles(subtitleFetch.then((result) => result.items), startupController.signal, () => { subtitleTimedOut = true; });
    // 首播关键路径只保留：元数据、单集进度、字幕目录。
    // 偏好（记住的来源/弹幕）与全量剧集列表延迟加载，失败不阻塞开播。
    // 单集进度：200+item=null 表示"这一集确实没有进度"（不再拉全量）；
    // 404/405 才表示旧服务端不支持该接口，回退全量。
    // 同集换源已持有内存权威进度：不再阻塞等待远程进度接口（避免慢网卡死或被目标源旧进度覆盖）。
    const fallbackProgressRequest = switchHandoff
      ? (startupReads.progress.then((progress) => { if (!canceled) setWatchProgress((prev) => ({ ...prev, ...progress })); }).catch(() => undefined), Promise.resolve({}) as typeof startupReads.progress)
      : startupReads.progress;
    const preferenceSnapshotRequest = queryClient.fetchQuery({ queryKey: ["preferences"], queryFn: endpoints.preferences })
      .then((payload) => payload.preferences)
      .catch(() => null);
    // 记住的播放来源只在水到渠成（3.5 秒内返回且尚未开播）时应用；
    // 晚到的偏好不得突然换源或覆盖用户刚做的选择。
    const preferenceForSourcePromise = Promise.resolve(preferencesRef.current);
    Promise.all([startupReads.metadata, fallbackProgressRequest, subtitleRequest, preferenceForSourcePromise])
      .then(([value, progress, subtitleCatalog, preferenceSnapshot]) => {
        if (canceled) return;
        const rememberedSource = switchHandoff ? switchHandoff.toSourceId : preferenceSnapshot?.episode_sources?.[sourcePreferenceKey];
        const target = sourceStartupRedirect(value, file, requestedSourceVersion, switchHandoff || requestedRoomId || roomIdRef.current ? undefined : rememberedSource);
        if (target) {
          sourceRedirected = true;
          if (switchHandoff) sourceSwitchHandoffRef.current.begin({ ...switchHandoff, toFile: target.index });
          navigate(buildSourceSwitchUrl(params, target.index, switchHandoff?.autoplay ?? autoplayRequested),
            { replace: true, state: { sourceVersion: target.source_version } });
          return;
        }
        if (switchHandoff) persistSwitchedSourceProgress(progressAccountId, isGuest, switchHandoff);
        // 播放来源已锁定：晚到的偏好只补弹幕/音量等外观设置。
        preferenceSnapshotRequest
          .then((latePreferences) => {
            if (canceled || !latePreferences) return;
            if (latePreferences.episode_sources?.[sourcePreferenceKey]
              && latePreferences.episode_sources[sourcePreferenceKey] !== rememberedSource) return;
            setDanmakuEnabled(latePreferences.danmaku_enabled !== false);
            const nextDanmakuSettings = normalizeDanmakuSettings(latePreferences.danmaku_settings);
            danmakuSettingsRef.current = nextDanmakuSettings;
            setDanmakuSettings(nextDanmakuSettings);
            syncSubtitleStyleFromPreferences(latePreferences.subtitle_style);
            const playbackModeFromPreference = latePreferences.player_playback_mode;
            void playbackModeFromPreference; // Late preferences must not change the active playback mode.
            let storedAudio = false;
            try { storedAudio = Boolean(localStorage.getItem(audioStorageKey)); } catch { /* 忽略 */ }
            if (!storedAudio) {
              const preferredVolume = Number(latePreferences.player_volume);
              const nextVolume = Number.isFinite(preferredVolume) ? preferredVolume : volumeRef.current;
              const nextMuted = latePreferences.player_muted === true;
              rememberAudio(nextVolume, nextMuted, false);
              if (videoRef.current) {
                videoRef.current.volume = volumeRef.current;
                videoRef.current.muted = mutedRef.current;
              }
            }
          });
        const availableSubtitles = resolvedSubtitles ?? subtitleCatalog.items;
        const initialSubtitle = startupCatalog.initial(availableSubtitles, subtitleCatalog.error, subtitleUserSelectedRef.current ? subtitleSelectionRef.current : null);
        startupCatalog.finish();
        const initialSubtitleMode = initialSubtitle.renderMode;
        setSubtitleId(initialSubtitle.id);
        setSubtitleRenderMode(initialSubtitleMode);
        originalSource.bind(value.file.source_version);
        setMeta(value);
        // 每集首帧计时起点（在 promise 回调内，避免 effect 体内 ref 写入告警）。
        playerMetrics().record("startup_reads_ready");
        firstFrameAtRef.current = 0;
        metaDurationRef.current = playbackDuration(value.duration, metaDurationRef.current, false);
        setDuration(metaDurationRef.current);
        setQuality(Number(value.file?.height || 0) || null);
        // 合并而非整体替换：单集查询只含当前集，换集时不能丢掉
        // 其余集（尤其刚看完那集）的进度记录。
        setWatchProgress((prev) => ({ ...prev, ...progress }));
        const video = videoRef.current;
        if (video) {
          sourceStartRef.current = 0;
          setSourceStartTime(0);
          const saved = readStartupPosition(progress);
          const hostState = roomRoleRef.current === "guest" ? roomHostStateRef.current : null;
          if (hostState) authoritativeStartRef.current = true;
          const preferredStart = hostState ? expectedRoomPosition(hostState) : saved;
          const startAt = hostState
            ? boundedPlaybackPosition(preferredStart, metaDurationRef.current)
            : switchHandoff
              ? boundedSourceSwitchStart(switchHandoff.position, metaDurationRef.current)
              : (preferredStart > 5 ? preferredStart : 0);
          // 用刚返回的 meta 直接计算（ref 闭包里的 meta 尚未更新）。
          clientTranscode.source(startupIdentity, value.file.compatibility_required === true);
          const startAudio = playbackAudio.load(audioEpisodeKey, startupIdentity, value.file, roomRoleRef.current !== "guest");
          const startMode = playbackModeRef.current;
          const sourceHeight = Number(value.file.height || 0);
          const manualStart = startMode === "manual"
            ? planManualStartup(readManualQuality(progressAccountId), sourceHeight, value.file.quality_options)
            : null;
          const startQuality = manualStart?.height ?? (sourceHeight || null);
          const bandwidthHint = readNetworkHint();
          const constrainedProfile = startMode === "auto" ? constrainedStartupProfile(value.file.size, Number(value.duration || 0), Number(value.file.height || 0), bandwidthHint) : null;
          const profileForStart = startupProfile(startMode, Number(value.file.height || 0), Boolean(value.playback_profiles?.multi_variant_available), constrainedProfile, bandwidthHint);
          const packagingMedia = { account: progressAccountId, bangumiId, episode, kind: episodeKind, file, source: value.file };
          const packagingForStart = startupOriginalPackaging({ media: packagingMedia, mode: startMode, burn: initialSubtitleMode === "burn", room: Boolean(roomIdRef.current) });
          playerMetrics().record("session_start", undefined, `mode=${startMode} profile=${manualStart?.profile || profileForStart || "legacy"}`);
          const adaptiveStart = preferAdaptiveStartup({ meta: value, mode: startMode, room: Boolean(roomIdRef.current), burn: initialSubtitleMode === "burn" });
          const forceTranscodeForMode = adaptiveStart || (startMode === "data-saver" && Boolean(profileForStart)) || Boolean(constrainedProfile) || Boolean(manualStart?.downgrade) || initialSubtitleMode === "burn" || Boolean(packagingForStart);
          if (constrainedProfile || adaptiveStart) playerMetrics().record("direct_skip", bandwidthHint ?? undefined, adaptiveStart ? "adaptive-auto" : constrainedProfile!);
          if (manualStart?.height) setQuality(manualStart.height);
          if (value.file.compatibility_required || forceTranscodeForMode || startAudio) {
            compatibilityStarted = true;
            video.removeAttribute("src");
            resumeAt.current = 0;
            setCurrent(startAt);
            void compatiblePlaybackRef.current(
              startAt,
              startQuality,
              initialSubtitleMode === "burn" ? initialSubtitle?.id || null : null,
              packagingForStart ? null : (manualStart?.profile ?? profileForStart),
              switchHandoff?.replaceLeaseKey ? [switchHandoff.replaceLeaseKey] : undefined,
              packagingForStart,
              value.file.height,
            ).catch((reason) => {
              if (canceled) return;
              if (packagingForStart) forgetOriginalPackaging(packagingMedia);
              dataGateRef.current?.demand();
              setError(reason instanceof Error ? reason : String(reason));
              setLoading(false);
            });
          } else {
            playbackAudio.activate(startupIdentity, undefined);
            video.preload = playbackIntentRef.current ? "auto" : "metadata";
            resumeAt.current = startAt;
            actionPosition.begin(startAt);
            setCurrent(startAt);
            video.src = originalSource.url();
            sourceIsHlsRef.current = false;
            scheduleBufferedAutoplayRef.current("first-play", undefined, { file: value.file, quality: Number(value.file.height || 0) || null, burn: false });
            playerMetrics().record("source_start", 0, "direct");
            // 直传命中说明该作品不需要兼容转码：停掉投机租约并清除提示。
            cancelSpeculativeReads();
            try { localStorage.removeItem(`aniplayer:compat-hint:${bangumiId}`); } catch { /* 忽略 */ }
          }
        }
      })
      .catch((reason) => { if (!canceled) { dataGateRef.current?.demand(); setError(reason instanceof Error ? reason : String(reason)); } })
      .finally(() => {
        if (!canceled) {
          startupCatalog.finish();
          // 偏好加载失败也让弹幕走默认设置，不再阻塞。
          if (!compatibilityStarted && !sourceRedirected) {
            setLoading(false);
          }
        }
      });
    return () => {
      canceled = true;
      startupController.abort();
      if (recoveryRetryTimerRef.current !== null) window.clearTimeout(recoveryRetryTimerRef.current);
      recoveryRetryTimerRef.current = null;
      recoveryRetryCountRef.current = 0;
      cancelBufferedAutoplay();
      pollAbortRef.current?.abort();
      cancelTranscodeStatus();
      hlsRecoveryControllerRef.current?.detach();
      transcodeAttemptRef.current += 1;
      const activeLease = activeTranscodeRef.current;
      activeTranscodeRef.current = null;
      stopTranscode(activeLease, true);
      // 显式关停客户端转码会话(2026-12-03 审查 D6): 不依赖 useBrowserClientTranscode
      // 的 effect 声明顺序兜底, close 幂等, 重复调用安全。
      clientTranscode.close();
      persistProgress(
        actionPosition.recovery(timeline.getSnapshot().position),
        playbackDuration(metaDurationRef.current, playbackVideo?.duration, sourceIsHlsRef.current),
        true,
      );
      hlsRef.current?.destroy();
      hlsRef.current = null;
    };
  }, [adaptiveQuality, actionPosition, audioEpisodeKey, audioStorageKey, autoplayRequested, bangumiId, beginSubtitleStartup, cancelBufferedAutoplay, cancelSpeculativeReads, cancelTranscodeStatus, clientTranscode, consumeStartupReads, dataGateRef, originalSource, dismissEpisodeEnd, episode, episodeKind, file, isGuest, navigate, params, persistProgress, playbackAudio, playbackModeStorageKey, progressAccountId, queryClient, readStartupPosition, rememberAudio, requestedRoomId, requestedSourceVersion, setCurrent, setDanmakuEnabled, setOpenMenu, setPlaybackMode, setProfileSelection, setSubtitleOffset, setWatchProgress, sourcePreferenceKey, startupIdentity, stopTranscode, syncSubtitleStyleFromPreferences, timeline, updatePlaybackIntent]);


  useEffect(() => {
    const deferredLeaseStops = deferredLeaseStopsRef.current;
    const unload = () => {
      saveNetworkHint(adaptiveQuality.throughputKbps());
      persistProgress(undefined, undefined, true);
      transcodeAttemptRef.current += 1;
      pollAbortRef.current?.abort();
      cancelTranscodeStatus();
      for (const lease of deferredLeaseStops.values()) stopTranscode(lease, true);
      deferredLeaseStops.clear();
      hlsRecoveryControllerRef.current?.detach();
      stopTranscode(activeTranscodeRef.current, true);
      activeTranscodeRef.current = null;
    };
    window.addEventListener("pagehide", unload);
    return () => {
      window.removeEventListener("pagehide", unload);
      // 卸载清理：取消挂起转码请求与恢复定时器，不留旧回调操作新媒体。
      transcodeAttemptRef.current += 1;
      pollAbortRef.current?.abort();
      cancelTranscodeStatus();
      for (const lease of deferredLeaseStops.values()) stopTranscode(lease, true);
      deferredLeaseStops.clear();
      hlsRecoveryControllerRef.current?.detach();
      hlsRecoveryControllerRef.current = null;
      cancelBufferedAutoplay();
    };
  }, [adaptiveQuality, cancelBufferedAutoplay, cancelTranscodeStatus, persistProgress, stopTranscode]);

  useEffect(
    () => () => {
      if (audioSaveTimerRef.current) window.clearTimeout(audioSaveTimerRef.current);
      guestDirectStallRef.current.reset();
    },
    [],
  );

  const guestAutoplayBlocked = roomRole === "guest" && autoplayBlocked;
  const playbackCommand = (command: PlaybackCommand) => runPlaybackCommand(command, {
    guest: () => roomRoleRef.current === "guest", video: () => videoRef.current,
    terminal: () => Boolean(error) || playbackTerminalRef.current || Boolean(hlsRecoveryControllerRef.current?.isGivenUp),
    blocked: () => autoplayBlocked || Boolean(error), intent: () => playbackIntentRef.current, loading: () => loadingRef.current,
    unlockGuest: () => {
      const state = roomHostStateRef.current;
      const video = videoRef.current;
      if (!guestAutoplayBlocked || !video || !state?.playing || state.buffering || roomCoordinator.holding) return false;
      void video.play().catch(() => showGestureHud(autoplayBlockedHud(), true));
      return true;
    },
    coordinate: requested => {
      if (roomRoleRef.current !== "host" || playbackTerminalRef.current || error || autoplayBlocked) return false;
      const sent = roomCoordinator.request(requested ? "play" : "pause", currentPlaybackPosition(), requested, speed);
      return requested && sent;
    },
    setIntent: updatePlaybackIntent, paused: () => { playerMetrics().record("user_pause"); setPlaying(false); },
    hint: message => showGestureHud(message, true), failed: reason => { setError(String(reason)); setLoading(false); },
    buffered: () => scheduleBufferedAutoplayRef.current(playbackSeek.phase(sourcePlaybackRef.current.started ? "resume" : "first-play")),
    fallback: async () => { await compatiblePlayback(recoveryPlaybackPosition()); },
    retry: async () => {
      playbackTerminalRef.current = false; hlsRecoveryControllerRef.current?.userRetry();
      if (!directPresentationRef.current?.userRetry()) await compatiblePlayback(recoveryPlaybackPosition());
    },
  });
  const togglePlay = () => playbackCommand("toggle");
  const controlPauses = playbackControlPauses(playbackRequested, playing && !error, autoplayBlocked || Boolean(error));
  const showEpisodeEnd = episodeEnded && !controlPauses && !loading && !error && roomRole !== "guest";
  const connectionNotice = playbackConnectionNotice(connectionState, playbackRequested);
  const showBufferNotice = playbackRequested && bufferNotice && !transcodeCatchingUp && !connectionNotice && !roomWaiting && !error;
  const showBufferSpeed = showBufferNotice && (bufferNotice === t("watch.bufferGate.networkBuffer") || bufferNotice === NETWORK_BUFFER_NOTICE);

  const playbackSeek = useWatchPlaybackSeek(mediaElement, startupIdentity, {
    video: () => videoRef.current, guest: () => roomRoleRef.current === "guest",
    intent: () => playbackIntentRef.current, sourceStart: () => sourceStartRef.current,
    clientBuffer: clientTranscode.active,
    duration: () => metaDurationRef.current, sourcePreparing: () => Boolean(pollAbortRef.current) || playbackTerminalRef.current,
    frontier: () => transcodedUntilRef.current, transcoding: () => Boolean(activeTranscodeRef.current),
    setIntent: updatePlaybackIntent,
    restart: value => compatiblePlayback(value, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, true), catchingUp: () => setTranscodeCatchingUp(true),
    clearLoading: () => setLoading(false), autoplay: () => scheduleBufferedAutoplayRef.current("seek"),
    suspendAutoplay: cancelBufferedAutoplay,
    playBuffered: () => videoRef.current?.play() ?? Promise.resolve(),
    denied: () => showGestureHud(guestSeekDeniedHud(), true), selected: value => { frameHold.begin(videoRef.current, value); sourceLifecycle.selected(value); },
    record: (kind, value, detail) => playerMetrics().record(kind, value, detail),
  }, playbackSeekOwnerRef);

  const { inputProps: seekInputProps, preview: previewSeek, commit: commitSeek } = useWatchSeekControl({
    identity: startupIdentity, seeking: seekingRef, resume: seekResumeRef, video: videoRef,
    intent: playbackIntentRef, guest: roomRoleRef,
    position: value => { dismissEpisodeEnd(); playbackSeek.cancel(); setCurrent(value); },
    seek: (value, resume) => roomRoleRef.current === "host" && roomCoordinator.request("seek", value, resume, speed)
      ? Promise.resolve() : playbackSeek.seek(value, resume),
    requestIntent: updatePlaybackIntent,
    clearKeyboard: clearKeyboard,
    failed: reason => { setError(reason instanceof Error ? reason : String(reason)); setLoading(false); },
    recover: () => scheduleBufferedAutoplayRef.current("recover"),
    denied: () => showGestureHud(guestSeekDeniedHud(), true),
  });

  const goToNextEpisode = useCallback(() => {
    if (!nextEpisode || roomRoleRef.current === "guest") return;
    updatePlaybackIntent(true);
    persistProgress(metaDurationRef.current || duration, metaDurationRef.current || duration, true);
    navigate(watchPlaybackHref(bangumiId, nextEpisode.episode, nextEpisode.file, nextEpisode.kind, roomId));
  }, [bangumiId, duration, navigate, nextEpisode, persistProgress, roomId, updatePlaybackIntent]);

  const switchPlaybackSource = useCallback((source: VideoSource) => {
    if ((source.source_version ? source.source_version === originalSource.version() : source.index === file) || roomRoleRef.current === "guest") { setOpenMenu(null); return; }
    const livePos = currentPlaybackPosition();
    const totalDuration = metaDurationRef.current || duration;
    const handoff = sourceSwitchHandoffRef.current.begin({
      bangumiId, episode, episodeKind, toFile: source.index, toSourceId: source.source_id,
      position: livePos > 0 ? livePos : recoveryPlaybackPosition(), duration: totalDuration,
      autoplay: playbackIntentRef.current, replaceLeaseKey: activeTranscodeRef.current?.key ?? null,
    });
    saveNetworkHint(adaptiveQuality.throughputKbps());
    persistProgress(handoff.position, totalDuration, true);
    const nextSources = { ...(preferencesRef.current.episode_sources || {}), [sourcePreferenceKey]: source.source_id };
    preferencesRef.current = { ...preferencesRef.current, episode_sources: nextSources };
    onPreferences({ episode_sources: nextSources });
    frameHold.begin(videoRef.current, handoff.position, true); setOpenMenu(null);
    navigate(buildSourceSwitchUrl(params, source.index, handoff.autoplay, roomId), { replace: true, state: { sourceVersion: source.source_version } });
    }, [adaptiveQuality, bangumiId, currentPlaybackPosition, duration, episode, episodeKind, file, frameHold, navigate, onPreferences, originalSource, params, persistProgress, recoveryPlaybackPosition, setOpenMenu, sourcePreferenceKey, roomId]);

  useEffect(() => {
    bindWatchRoomCoordinator({
      roomCoordinator, videoRef, sourceStartRef, metaDurationRef, roomRoleRef, roomHostStateRef,
      roomStartupUntilRef, cancelGuestSync: () => guestPlayback.cancel(), playbackIntentRef, guestSeekIntentRef,
      guestCorrectionWindowRef, guestLocallyStarvedRef, cancelBufferedAutoplay,
      readRoomMedia: () => ({
        video: videoRef.current, sourceStart: sourceStartRef.current, duration: metaDurationRef.current,
        hls: sourceIsHlsRef.current, preparing: loadingRef.current || Boolean(pollAbortRef.current),
        transcodedUntil: activeTranscodeRef.current ? transcodedUntilRef.current : 0,
        weak: (adaptiveQuality.throughputKbps() ?? readNetworkHint() ?? Infinity) < 900,
      }),
      cancelManualPreparation: () => cancelManualPreparationRef.current(),
      cancelPlaybackSeek: () => playbackSeekOwnerRef.current?.cancel("room-sync"),
      rebuildMedia: (position, abort) => compatiblePlaybackRef.current(position, undefined, undefined, undefined,
        undefined, undefined, undefined, undefined, undefined, abort, true),
      onPositioned: position => { sourceLifecycle.selected(position); setCurrent(position); },
      updatePlaybackIntent, setRoomWaiting, setSpeed,
      scheduleResume: () => scheduleBufferedAutoplayRef.current("resume"),
    });
  }, [adaptiveQuality, cancelBufferedAutoplay, guestPlayback, roomCoordinator, setCurrent, sourceLifecycle, updatePlaybackIntent]);

  useEffect(() => {
    if (coordinatedMedia !== startupIdentity || !roomId || roomRole !== "host" || !meta
      || !roomStartupUntilRef.current || !playbackIntentRef.current || sourcePlaybackRef.current.started || roomCoordinator.holding) return;
    const identity = `${roomId}:${startupIdentity}`;
    if (coordinatedStartupRef.current !== identity && roomCoordinator.request("play", currentPlaybackPosition(), true, speed)) {
      coordinatedStartupRef.current = identity;
      roomStartupUntilRef.current = performance.now() + 1500;
    }
  }, [coordinatedMedia, currentPlaybackPosition, meta, roomCoordinator, roomId, roomRole, speed, startupIdentity]);

  useEffect(() => {
    guestPlayback.bind({
      roomCoordinator, roomRoleRef, roomHostStateRef, guestStartupGateRef, guestSeekIntentRef,
      guestCorrectionWindowRef, guestHostBufferGraceRef, guestLocallyStarvedRef, loadingRef, videoRef,
      metaDurationRef, sourceStartRef, playbackIntentRef, bufferGateTimerRef, bufferGateWaitStartRef,
      transcodedUntilRef, transcodeAttemptRef, updatePlaybackIntent, setCurrent, setSpeed, setRoomWaiting,
      onPositioned: sourceLifecycle.selected,
      requestPending: () => hasPendingMediaRequest(hlsRef.current),
      hasTranscode: () => Boolean(activeTranscodeRef.current),
      started: () => sourcePlaybackRef.current.started,
      scheduleResume: (phase, ready) => scheduleBufferedAutoplayRef.current(phase, ready),
      rebuild: (target, directSourceFailing, signal) => compatiblePlaybackRef.current(
        target,
        quality,
        subtitleRenderMode === "burn" ? subtitleId : null,
        directSourceFailing ? nativeRecoveryProfile({ mode: playbackModeRef.current, sourceHeight: Number(meta?.file.height || 0),
          multiVariant: Boolean(meta?.playback_profiles?.multi_variant_available), bandwidthKbps: readNetworkHint(),
          fallbackProfile: initialProfileForMode("auto", profileLadderRef.current)?.id ?? null }) : undefined,
        undefined, undefined, undefined, undefined, undefined, signal, true,
      ),
    });
  }, [guestPlayback, roomCoordinator, sourceLifecycle, bufferGateTimerRef, bufferGateWaitStartRef,
    updatePlaybackIntent, setCurrent, quality, subtitleRenderMode, subtitleId, meta]);
  useEffect(() => () => guestPlayback.cancel(), [guestPlayback, roomId, startupIdentity]);

  const {
    roomDialog, setRoomDialog, roomInfo, roomMembers, roomName, setRoomName, roomError,
    setRoomError, roomBusy, createRoom, leaveRoom, switchRoomMedia,
  } = useWatchRoomMembership({
    roomId, roomRole, roomRoleRef, roomCoordinator,
    setRoomId: id => { roomIdRef.current = id; setRoomId(id); },
    setRoomRole: role => { roomRoleRef.current = role; setRoomRole(role); },
    bangumiId, episode, file, episodeKind, currentEpisode, title: meta?.title, startupIdentity,
    setRoomWaiting, setCoordinatedMedia, onGuest: () => { roomStartupUntilRef.current = 0; },
    followState: (state, force) => { void guestPlayback.receive(state, force); },
    resetPlayback: () => {
      guestPlayback.cancel();
      roomHostStateRef.current = null;
      guestSeekIntentRef.current.reset();
      guestCorrectionWindowRef.current.reset();
      guestHostBufferGraceRef.current.reset();
      guestDirectStallRef.current.reset();
      guestLocallyStarvedRef.current = false;
      if (videoRef.current) videoRef.current.playbackRate = speed;
    },
    hostState: () => {
      const video = videoRef.current;
      return video && {
        position: sourceStartRef.current + (video.currentTime || 0),
        duration: playbackDuration(metaDurationRef.current || duration, video.duration, sourceIsHlsRef.current),
        playing: !video.paused,
        buffering: roomCoordinator.holding || (playbackIntentRef.current && (roomBufferingRef.current || loadingRef.current || bufferGateTimerRef.current !== null)),
        playback_rate: video.playbackRate || 1,
      };
    },
  });

  const noteGuestBuffering = (video: HTMLVideoElement) => handleGuestBufferingNotice({
    video, notice: localRoomBufferNotice(), videoRef, roomRoleRef, roomHostStateRef, sourceIsHlsRef,
    hasActiveTranscode: () => Boolean(activeTranscodeRef.current), loadingRef, playbackIntentRef,
    guestLocallyStarvedRef, guestDirectStallRef, setRoomWaiting,
    forceSync: state => { void guestPlayback.receive(state, true); },
  });

  const toggleDanmaku = async () => {
    const previous = danmakuEnabled;
    const next = !previous;
    setDanmakuEnabled(next);
    setDanmakuMatchOpen(false);
    setDanmakuError("");
    if (isGuest) return;
    try {
      await endpoints.patchPreferences({ danmaku_enabled: next });
    } catch (reason) {
      setDanmakuEnabled(previous);
      setDanmakuError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  const changeDanmakuSettings = (patch: Partial<DanmakuSettings>) => {
    const next = normalizeDanmakuSettings({ ...danmakuSettingsRef.current, ...patch });
    danmakuSettingsRef.current = next;
    setDanmakuSettings(next);
  };

  const commitDanmakuSettings = async () => {
    setDanmakuError("");
    if (isGuest) return;
    try {
      await endpoints.patchPreferences({ danmaku_settings: danmakuSettingsRef.current });
    } catch (reason) {
      setDanmakuError(reason instanceof Error ? reason.message : String(reason));
    }
  };

  const resetDanmakuSettings = () => {
    changeDanmakuSettings(DEFAULT_DANMAKU_SETTINGS);
    window.setTimeout(() => { void commitDanmakuSettings(); }, 0);
  };

  const canManageDanmaku = user.is_admin || user.permissions.includes("settings.manage");

  const manualQuality = useManualQualitySwitch(`${startupIdentity}:${subtitleRenderMode}:${subtitleId ?? ""}`, {
    read: () => ({ video: videoRef.current, hls: hlsRef.current, attempt: transcodeAttemptRef.current,
      busy: loadingRef.current || Boolean(pollAbortRef.current) || seekingRef.current,
      playing: playbackIntentRef.current && roomRoleRef.current !== "guest" && sourcePlaybackRef.current.started }),
    prepare: () => ({ bangumiId, episode, episodeKind, file, sourceVersion: originalSource.version(),
      audioStream: playbackAudio.read(startupIdentity)?.track.stream_index, subtitle: subtitleRenderMode === "burn" ? subtitleId : null,
      position: currentPlaybackPosition, duration: metaDurationRef.current || duration,
      weak: (readNetworkHint() ?? Infinity) < 900, stop: stopTranscode }),
    profile: height => profileLadder.find(item => item.height === height)?.id ?? null,
    alreadyPlaying: height => qualityPresentation.alreadyPlaying(height, loadingRef.current || Boolean(pollAbortRef.current)),
    actualHeight: qualityPresentation.actualHeight, lock: qualityPresentation.lockManual,
    persist: height => writeManualQuality(progressAccountId, height),
    select: (height, profile, sameStream) => {
      setQuality(height);
      setPlaybackMode("manual");
      writeManualQuality(progressAccountId, height);
      if (!sameStream && profile) setProfileSelection(profile);
    },
    attach: (position, height, profile, prepared) =>
      compatiblePlayback(position, height, undefined, profile, undefined, undefined, undefined, undefined, prepared),
    failed: (reason, foreground) => {
      if (!foreground) { playerMetrics().record("manual_quality_prepare_failed"); return; }
      setError(reason instanceof Error ? reason : String(reason));
      setLoading(false);
    },
  });
  const { cancelPreparation: cancelManualPreparation } = manualQuality;
  useEffect(() => { cancelManualPreparationRef.current = cancelManualPreparation; }, [cancelManualPreparation]);
  const switchQuality = (height: number, viaLock = false) => {
    playbackTerminalRef.current = false;
    hlsRecoveryControllerRef.current?.userRetry();
    setOpenMenu(null);
    updatePlaybackIntent(playbackIntentRef.current || Boolean(videoRef.current && !videoRef.current.paused));
    return manualQuality.change(height, viaLock);
  };

  const selectPlaybackAudio = async (track: PlaybackAudioTrack | null) => {
    if (!meta || loadingRef.current || roomRoleRef.current === "guest") return;
    setOpenMenu(null);
    if ((track?.stream_index ?? null) === (attachedAudio?.identity === startupIdentity ? attachedAudio.stream : null) && !error) return;
    manualQuality.cancel();
    playbackTerminalRef.current = false;
    hlsRecoveryControllerRef.current?.userRetry();
    originalPackagingRef.current.clear();
    playbackAudio.select(audioEpisodeKey, startupIdentity, track, meta.file);
    const position = currentPlaybackPosition();
    updatePlaybackIntent(playbackIntentRef.current || Boolean(videoRef.current && !videoRef.current.paused));
    frameHold.begin(videoRef.current, position, true);
    try { await compatiblePlayback(position, quality, undefined, activeProfileRef.current ?? undefined); }
    catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); setLoading(false); }
  };

  /** 播放模式切换：自动/省流量/原画。手动清晰度见 switchQuality。 */
  const selectPlaybackMode = async (mode: PlaybackMode) => {
    playbackTerminalRef.current = false;
    hlsRecoveryControllerRef.current?.userRetry();
    setOpenMenu(null);
    manualQuality.cancel();
    if (mode === playbackMode) return;
    if (mode === "manual") { await qualityPresentation.lockManual(); return; }
    setPlaybackMode(mode);
    originalPackagingRef.current.clear();
    const video = videoRef.current;
    const position = currentPlaybackPosition();
    updatePlaybackIntent(playbackIntentRef.current || Boolean(video && !video.paused));
    if (mode === "data-saver") {
      const target = profileLadder[0]?.id || null;
      if (target) {
        await switchToProfile(target, "省流量模式");
        return;
      }
    }
    if (mode === "original") {
      if (meta && !meta.file.compatibility_required && !playbackAudio.read(startupIdentity)) {
        frameHold.begin(videoRef.current, position, true); clientTranscode.close();
        playbackSeekOwnerRef.current?.sourceChanging();
        // 原画保留原文件路线：先取消在途准备，避免旧 attach 晚到覆盖直传。
        transcodeAttemptRef.current += 1;
        pollAbortRef.current?.abort();
        cancelTranscodeStatus();
        cancelBufferedAutoplay();
        hlsRecoveryControllerRef.current?.detach();
        hlsRecoveryControllerRef.current = null;
        hlsRef.current?.destroy();
        hlsRef.current = null;
        stopTranscode(activeTranscodeRef.current);
        activeTranscodeRef.current = null;
        setProfileSelection(null);
        setQuality(Number(meta.file.height || 0) || null);
        // 直传原画无法烧录字幕; 否则 renderMode 会停留在 burn, 字幕既不烧录
        // 也不挂 track, 切换后整段字幕消失。恢复为外挂轨道。
        if (subtitleRenderMode === "burn") setSubtitleRenderMode("track");
        video?.pause();
        sourceStartRef.current = 0;
        sourceIsHlsRef.current = false;
        setSourceStartTime(0);
        resumeAt.current = position;
        actionPosition.begin(position);
        loadingRef.current = true;
        setLoading(true);
        if (video) video.src = originalSource.url();
        return;
      }
      // 不兼容源的原画 = 按源高度走兼容转码（不标成受限档位）。
      setProfileSelection(null);
      try {
        await compatiblePlayback(position, Number(meta?.file.height || 0) || null, undefined, null);
      } catch (reason) {
        setError(reason instanceof Error ? reason : String(reason));
        setLoading(false);
      }
      return;
    }
    if (mode === "auto") {
      if (manualQuality.resumeAuto()) return;
      if (meta?.file.compatibility_required || activeTranscodeRef.current || meta?.playback_profiles?.source_height_adaptive?.length) {
        // 已经在转码：按自动模式的保守档位重建一次。
        const target = startupProfile("auto", Number(meta?.file.height || 0), Boolean(meta?.playback_profiles?.multi_variant_available), null, readNetworkHint());
        try {
          await compatiblePlayback(position, undefined, undefined, target);
        } catch (reason) {
          setError(reason instanceof Error ? reason : String(reason));
          setLoading(false);
        }
      } else {
        // 兼容源保持直传，等吞吐/缓冲证据决定是否降档。
        setProfileSelection(null);
      }
    }
  };

  /** 统计面板的原始码率输入(size/duration, 源自 /api/video/meta): memo 保持
   * 引用稳定, 避免面板的 1Hz 采样 effect 随页面重渲染反复重挂。 */
  const statsSource = useMemo(
    () => (meta ? { size: Number(meta.file.size || 0), duration: Number(meta.duration || 0), audioCodec: meta.file.audio_codec } : null),
    [meta],
  );

  const watchComments = useMemo(() => (
    <div className="watch-comments" onPointerEnter={() => dataGateRef.current?.demand()} onFocusCapture={() => dataGateRef.current?.demand()}>
      {commentsReady && <Suspense fallback={<div className="cast-empty">{t("watch.page.commentsLoading")}</div>}><BgmComments userId={user.id}
        subjectId={catalogItem?.bangumi_tv?.subject?.id}
        episode={currentEpisode?.official_episode ?? episode}
        episodeKind={episodeKind}
        episodeName={currentEpisode?.name}
        episodeOriginalName={currentEpisode?.name_original}
        disabled={roomRole === "guest"}
      /></Suspense>}
    </div>
  ), [catalogItem, commentsReady, currentEpisode, dataGateRef, episode, episodeKind, roomRole, t, user.id]);

  const danmuControls = <WatchDanmuControls fullscreen={fullscreen} enabled={danmakuEnabled} loading={danmakuLoading}
    onToggle={() => { void toggleDanmaku(); }} openMenu={openMenu} onOpen={setOpenMenu} composer={isGuest ? undefined : danmuComposer}>
    <DanmakuSettingsPanel loading={danmakuLoading} count={danmakuPayload?.count || 0}
      settings={danmakuSettings} fonts={danmakuFonts} fontsLoading={danmakuFontsLoading} fontsError={danmakuFontsError}
      onRequestFonts={loadDanmakuFonts}
      canManage={canManageDanmaku && !isGuest} refreshing={danmakuLoading} onChange={changeDanmakuSettings}
      onCommit={() => { void commitDanmakuSettings(); }} onReset={resetDanmakuSettings} onRefresh={() => { void refreshDanmaku(); }} />
  </WatchDanmuControls>;

  return (
    <main ref={watchPageRef} className="watch-page" onPointerMove={(event) => { if (event.pointerType === "mouse") showControls(); }}>
      {!softFullscreen && (
        <header className="watch-header glass-surface">
          <button data-middle-href={libraryHref(bangumiId, "installment")} onClick={() => navigate(libraryHref(bangumiId, "installment"))}><ArrowLeft />{t("watch.page.backToBangumi")}</button>
          <div>
            <strong>{meta?.title || catalogItem?.title || t("watch.page.preparingTitle")}</strong>
            <span>{meta ? `${episodeDisplayLabel(episodeKind, currentEpisode, meta.episode)}${user.is_admin && meta.file.name ? ` · ${meta.file.name}` : ""}` : ""}</span>
          </div>
        </header>
      )}
      <div className="watch-layout">
        <div className="watch-main">
        <div
          ref={theaterRef}
          className={`watch-theater ${controls ? "controls-visible" : ""} ${softFullscreen ? "soft-fullscreen" : ""} ${webLandscape ? "web-landscape" : ""}`}
          onClick={handleSurfaceClick}
          onDoubleClick={handleSurfaceDoubleClick}
          onPointerDown={handleGestureStart}
          onPointerMove={handleGestureMove}
          onPointerUp={finishGesture}
          onPointerCancel={finishGesture}
          onLostPointerCapture={(event) => stopTouchGesture(event.pointerId)}
          onContextMenu={(event) => {
            event.preventDefault();
            if (!isMobileGesture()) setContextMenuAnchor({ x: event.clientX, y: event.clientY });
          }}
        >
          <video
            key={playbackMediaKey(bangumiId, episode, file, episodeKind)}
            ref={bindVideoElement}
            playsInline
            preload="metadata"
            poster={autoplayRequested || meta?.cover === "/static/monitor-hero.png" ? undefined : meta?.cover || undefined}
            style={{ filter: composeVideoFilter(brightness, videoColor) }}
            onLoadStart={() => { frameHold.sourceLoaded(); sourcePlaybackRef.current.reset(); }}
            onProgress={() => {
              // Native direct playback has no FRAG_BUFFERED callback. Recheck
              // newly downloaded data promptly instead of paying the 500ms poll.
              if (!hlsRef.current && bufferGateTimerRef.current !== null) bufferGateEvaluateRef.current?.();
            }}
            onSeeking={dismissEpisodeEnd}
            onPlay={(event) => {
              if (roomCoordinator.holding || performance.now() < roomStartupUntilRef.current
                || (roomRoleRef.current !== "guest" && !playbackIntentRef.current)) {
                event.currentTarget.pause();
                return;
              }
              setPlaying(true);
            }}
            onPlaying={() => {
              playerMetrics().record("playing");
              setConnectionState(state => state === "recovering" ? "online" : state);
              hlsStableResetRef.current();
              recoveryRetryCountRef.current = 0;
              roomBufferingRef.current = false;
              guestLocallyStarvedRef.current = false;
              setTranscodeCatchingUp(false);
              setBufferNotice(null);
              guestDirectStallRef.current.reset();
              if (!guestPlaybackHeld(roomRoleRef.current, roomHostStateRef.current)) setRoomWaiting("");
            }}
            onCanPlay={(event) => {
              setTranscodeCatchingUp(false);
              setBufferNotice(null);
              // 统一缓冲门槛入口：不直接 play()（canplay 只代表有少量数据）。
              if (playbackIntentRef.current && !seekingRef.current && event.currentTarget.paused) {
                if (playbackSeek.waiting()) return;
                scheduleBufferedAutoplayRef.current(playbackSeek.phase(sourcePlaybackRef.current.started ? "resume" : "first-play"));
              }
            }}
            onWaiting={(event) => {
              if (!playbackIntentRef.current) return;
              if (playbackSeek.waiting()) { roomBufferingRef.current = true; hlsRecoveryControllerRef.current?.notifyInterrupted(); return; }
              const waitingVideo = event.currentTarget;
              const waitingAhead = videoBufferedAhead(waitingVideo);
              const waitingState = { hasPlayed: sourcePlaybackRef.current.started, paused: waitingVideo.paused, seeking: waitingVideo.seeking || seekingRef.current, readyState: waitingVideo.readyState, ahead: waitingAhead };
              playerMetrics().record("waiting_state", waitingAhead, JSON.stringify(waitingState));
              // A queued waiting event can arrive after a fragment already restored
              // HAVE_FUTURE_DATA. Do not pause a healthy stream to fill an 8s gate.
              if (deferInternalSeekWaiting({ hlsAttached: hlsRef.current !== null, mediaSeeking: waitingVideo.seeking, controlledSeeking: seekingRef.current, paused: waitingVideo.paused, ahead: waitingAhead })) {
                // Let the engine's short gap correction finish. Pausing here can
                // interrupt its seek and replace it with an unrelated rebuffer gate.
                playerMetrics().record("internal_seek_wait", waitingAhead);
                return;
              }
              if (ignoreTransientWaiting(waitingState)) return;
              roomBufferingRef.current = true;
              hlsRecoveryControllerRef.current?.notifyInterrupted();
              if (playbackIntentRef.current && !seekingRef.current) scheduleBufferedAutoplayRef.current(sourcePlaybackRef.current.started ? "rebuffer" : "first-play");
              if (playbackIntentRef.current && !seekingRef.current) playerMetrics().record("waiting");
              const waitingPosition = sourceStartRef.current + (waitingVideo.currentTime || 0);
              // 有效卡顿：排除 seek 过程、用户暂停与源切换恢复期。
              const inSourceSettle = lastSourceStartAtRef.current > 0 && Date.now() - lastSourceStartAtRef.current < 4_000;
              if (sourcePlaybackRef.current.started && !seekingRef.current && !inSourceSettle && playbackIntentRef.current) {
                const stalls = stallWindowRef.current.record(Date.now(), waitingVideo.currentSrc || waitingVideo.src, waitingVideo.playbackRate || 1);
                playerMetrics().record("stall", stalls, `pos=${waitingPosition.toFixed(1)}`);
                setBufferNotice(networkBufferNotice());
                // 卡顿瞬间立即评估降档，不等 1.5 秒轮询错过低缓冲窗口。
                adaptiveQuality.evaluate();
                // 程序保持：缓冲不足时暂停，防止浏览器用残余数据自动续播
                // 绕过门槛。只暂停、不清播放意图；gate 满足后由统一入口恢复。
                if (!waitingVideo.paused && videoBufferedAhead(waitingVideo) < 1) {
                  waitingVideo.pause();
                  scheduleBufferedAutoplayRef.current(sourcePlaybackRef.current.started ? "rebuffer" : "first-play");
                }
              }
              if (
                roomRoleRef.current !== "guest"
                && activeTranscodeRef.current
                && seekAheadOfTranscodeFrontier(waitingPosition, transcodedUntilRef.current)
              ) {
                setTranscodeCatchingUp(true);
              }
              noteGuestBuffering(waitingVideo);
            }}
            onStalled={(event) => {
              const video = event.currentTarget;
              if (!playbackIntentRef.current || video.seeking || video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA
                || videoBufferedAhead(video) >= 1) return;
              roomBufferingRef.current = true;
              noteGuestBuffering(video);
            }}
            onPause={() => { hlsRecoveryControllerRef.current?.notifyInterrupted(); setPlaying(false); persistProgress(undefined, meta?.duration || duration); }}
            onEnded={event => onMediaEnded(event.currentTarget.currentTime, event.currentTarget.duration)}
            onTimeUpdate={(event) => {
              const value = currentPlaybackPosition();
              if (acousticSegments.length > 0) setAcousticTime(value);
              if (seekingRef.current) return;
              if (!event.currentTarget.paused && event.currentTarget.readyState >= 3) hlsStableResetRef.current();
              setCurrent(value);
              const remembered = recoveryPlaybackPosition();
              const bucket = localProgressBucket(remembered);
              if (bucket !== null && bucket !== lastLocalProgressBucket.current) {
                lastLocalProgressBucket.current = bucket;
                try { localStorage.setItem(progressKey, String(remembered)); } catch { /* 忽略 */ }
                // 离线时本地进度进入带修订的待补写队列，联网后合并。
                if (typeof navigator !== "undefined" && !navigator.onLine) {
                  queuePendingProgress({
                    accountId: progressAccountId,
                    episodeKind,
                    bangumiId,
                    episode,
                    file,
                    position: remembered,
                    duration: playbackDuration(metaDurationRef.current || duration, event.currentTarget.duration, sourceIsHlsRef.current),
                    revision: Date.now(),
                  });
                }
              }
              if (Date.now() - lastProgressSave.current > 10_000) persistProgress(undefined, meta?.duration || duration);
            }}
            onLoadedMetadata={sourceLifecycle.metadataLoaded}
            onVolumeChange={(event) => {
              rememberAudio(event.currentTarget.volume, event.currentTarget.muted);
            }}
            onError={event => {
              if (!clientTranscode.handlesMediaError(event.currentTarget, originalSource.url(), startupIdentity)) sourceLifecycle.mediaError(event);
            }}
          >
            <PreparedSubtitleTrack url={isAiGeneratedSubtitle ? null : subtitleUrl} generation={subtitleTrackGeneration} video={mediaElement}
              onLoading={setSubtitleLoading} onErrorText={setSubtitleError} onFailed={handleSubtitleTrackError} />
          </video>
          <canvas aria-hidden="true" hidden ref={bindHeldFrame} className="watch-frame-hold" style={{ filter: composeVideoFilter(brightness, videoColor) }} />
          {isAiGeneratedSubtitle && (
            <AiSubtitleOverlay
              url={subtitleUrl}
              generation={subtitleTrackGeneration}
              video={mediaElement}
              offset={subtitleOffset}
              style={subtitleStyle}
              customFontFamily={customFontFamily}
              onLoading={setSubtitleLoading}
              onErrorText={setSubtitleError}
              onFailed={handleSubtitleTrackError}
            />
          )}
          <DanmakuLayer media={mediaElement} comments={danmakuPayload?.comments || []} enabled={danmakuEnabled && danmakuPayload?.state === "ready"} sourceStartTime={sourceStartTime} font={selectedDanmakuFont} settings={danmakuSettings} />
          <SongRecognitionBadge segments={acousticSegments} currentTime={acousticTime} enabled={songBadgeEnabled} compactTop={isGuest || fullscreen || softFullscreen} isPlaying={playing} autoDismissSec={preferences.song_badge_duration_sec} />
          <div className="player-episode-title">{episodeDisplayLabel(episodeKind, currentEpisode, episode)} <strong>{episodeName(currentEpisode, t) || meta?.title || ""}</strong></div>
          {!isGuest && <button
            type="button"
            className={`watch-room-button ${roomId ? "active" : ""}`}
            aria-label={roomId ? t("watch.room.viewRoomAria") : t("watch.room.createRoomAria")}
            onClick={(event) => {
              event.stopPropagation();
              setRoomError("");
              if (!roomName) setRoomName(defaultRoomName(meta?.title));
              setRoomDialog(true);
            }}
          >
            <Users />
            {roomId && <span>{roomMembers || 1}</span>}
          </button>}
          {manualQuality.notice !== null && <div className="room-sync-hud" role="status">{t("watch.page.qualitySwitchedPrefix")}{manualQuality.notice}{t("watch.page.qualitySwitchedSuffix")}</div>}
          {gestureHud && (
            <div className={`player-gesture-hud ${hudIndicatesFastForward(gestureHud, t) ? "hold-forward" : ""}`}>
              {gestureHud}
            </div>
          )}
          {roomWaiting && <div className={`room-sync-hud ${roomRole === "guest" ? "guest" : ""}`}>
            <i />{roomWaiting}
            {(roomWaiting === t("watch.bufferSpeed.localRoomBuffer") || roomWaiting === LOCAL_ROOM_BUFFER_NOTICE) && !connectionNotice && !error && <WatchBufferDownloadSpeed hlsRef={hlsRef} videoRef={videoRef} fileSizeBytes={meta?.file.size} durationSeconds={meta?.duration} />}
          </div>}
          {playbackRequested && transcodeCatchingUp && <div className="room-sync-hud"><i />{t("watch.page.catchingUp")}</div>}
          <WatchBudgetNotice limited={networkLimited} noticeKind={budgetNoticeKind} mode={playbackMode} requested={playbackRequested}
            error={Boolean(error)} menuOpen={openMenu !== null} catchingUp={transcodeCatchingUp} autoplayBlocked={autoplayBlocked}
            connectionNotice={connectionNotice} roomWaiting={roomWaiting}
            onDataSaver={() => { void selectPlaybackMode("data-saver"); }} onContinue={adaptiveQuality.dismissNetworkNotice} />
          {showBufferNotice && (!networkLimited || showBufferSpeed) && !loading && <div className="room-sync-hud">
            <i />{bufferNotice}{showBufferSpeed && <WatchBufferDownloadSpeed hlsRef={hlsRef} videoRef={videoRef} fileSizeBytes={meta?.file.size} durationSeconds={meta?.duration} />}
          </div>}
          {connectionNotice && <div className={`room-sync-hud ${connectionState === "offline" ? "offline" : ""}`}><i />{connectionNotice}</div>}
          {downgradeNotice && <div className="subtitle-toast loading"><i /><span>{downgradeNotice}</span></div>}
          {loading && <div className="player-loading"><i /><span>
            {showBufferSpeed ? <>{bufferNotice}<WatchBufferDownloadSpeed hlsRef={hlsRef} videoRef={videoRef} fileSizeBytes={meta?.file.size} durationSeconds={meta?.duration} /></> : t("watch.page.preparingVideo")}
          </span></div>}
          {subtitleLoading && !loading && <div className="subtitle-toast loading"><i /><span>{t("watch.page.loadingSubtitle")}</span></div>}
          {subtitleError && <div className="subtitle-toast error">{subtitleError}</div>}
          {showEpisodeEnd && <WatchEpisodeEnd account={user.id} bangumiId={bangumiId} episode={episode} episodes={episodes}
            next={nextEpisode} cover={episodeMedia.data?.cover || meta?.cover} onNext={goToNextEpisode} />}
          {!showEpisodeEnd && !controlPauses && !loading && <PlayerCenterPlay disabled={roomRole === "guest" && !guestAutoplayBlocked} onPlay={() => void playbackCommand("play")} />}
          {error && <WatchPlaybackError error={error} online={connectionState !== "offline"} guest={roomRole === "guest"}
            onSource={(meta?.files?.length ?? 0) > 1 ? () => { showControls(); setOpenMenu("sources"); } : undefined}
            onRetry={compatibility => {
              playbackTerminalRef.current = false;
              hlsRecoveryControllerRef.current?.userRetry();
              if (!compatibility && directPresentationRef.current?.userRetry()) return;
              void compatiblePlayback(recoveryPlaybackPosition()).catch(reason => { setError(reason instanceof Error ? reason : String(reason)); setLoading(false); });
            }} />}
          {danmakuError && <div className="danmaku-toast">{danmakuError}</div>}
          {!isGuest && danmakuMatchOpen && (danmakuPayload?.candidates?.length || 0) > 0 && <div className="danmaku-match-panel"><header><strong>{t("watch.page.danmakuMatchTitle")}</strong><button type="button" onClick={() => setDanmakuMatchOpen(false)}>{t("watch.common.close")}</button></header><div>{danmakuPayload?.candidates?.map((candidate) => <button key={candidate.episode_id} type="button" disabled={danmakuLoading} onClick={() => chooseDanmaku(candidate.episode_id)}><b>{candidate.anime_title}</b><span>{candidate.episode_title}</span></button>)}</div></div>}
          <div
            className="modern-controls"
            onPointerEnter={(event) => { if (event.pointerType === "mouse") holdControls(); }}
            onPointerLeave={(event) => { if (event.pointerType === "mouse") releaseControls(); }}
            onFocusCapture={(event) => {
              if (event.target instanceof HTMLElement && event.target.matches(":focus-visible")) holdControls();
            }}
            onBlurCapture={(event) => {
              if (!event.currentTarget.contains(event.relatedTarget)) releaseControls();
            }}
            onClick={(event) => event.stopPropagation()}
            onDoubleClick={(event) => event.stopPropagation()}
            onPointerDown={(event) => event.stopPropagation()}
            onPointerMove={(event) => event.stopPropagation()}
            onPointerUp={(event) => event.stopPropagation()}
          >
            <IconButton
              label={roomRole === "guest" && !guestAutoplayBlocked ? t("watch.page.hostControlsPlayback") : controlPauses ? t("watch.page.pause") : t("watch.page.play")}
              disabled={roomRole === "guest" && !guestAutoplayBlocked}
              onClick={() => void playbackCommand(controlPauses ? "pause" : "play")}
            >
              {controlPauses ? <Pause /> : <Play />}
            </IconButton>
            <IconButton
              label={nextEpisode ? t("watch.page.nextEpisode", { ep: episodeDisplayNumber(nextEpisode) }) : t("watch.page.noNextEpisode")}
              disabled={!nextEpisode || roomRole === "guest"}
              onClick={goToNextEpisode}
            >
              <SkipForward />
            </IconButton>
            <PlayerTimelineControl timeline={timeline} active={controls} segments={acousticTimelineSegments} inputProps={{ ...seekInputProps, disabled: roomRole === "guest" }} />
            <div className="volume-control">
              <IconButton label={muted ? t("watch.page.unmute") : t("watch.page.mute")} onClick={() => {
                if (videoRef.current) {
                  videoRef.current.muted = !videoRef.current.muted;
                  rememberAudio(videoRef.current.volume, videoRef.current.muted);
                }
              }}>{muted || volume === 0 ? <VolumeX /> : <Volume2 />}</IconButton>
              <div className="volume-popover"><input aria-label={t("watch.page.volume")} type="range" min={0} max={1} step={0.01} value={muted ? 0 : volume} onChange={(event) => {
                if (videoRef.current) {
                  videoRef.current.volume = Number(event.target.value);
                  videoRef.current.muted = false;
                  rememberAudio(videoRef.current.volume, false);
                }
              }} /></div>
            </div>
            <ControlMenu name="subtitles" label={t("watch.page.subtitleLabel")} icon={<Captions />} open={openMenu === "subtitles"} onOpen={setOpenMenu} onClose={() => setOpenMenu(null)} wide>
              <SubtitleMenu key={startupIdentity} bangumiId={bangumiId} episode={episode} file={file} kind={episodeKind} selected={subtitleId} items={subtitleItems} loading={subtitleCatalogLoading} catalogError={subtitleCatalogError} onRefresh={async () => { await refreshSubtitleCatalog(); }} canUpload={user.is_admin || user.permissions.includes("subtitle.upload")} canSearch={user.is_admin || user.permissions.includes("subtitle.search")} canAi={canAiSubtitle} onAiGenerate={() => setAiSubtitleOpen(true)} canHardsub={canHardsub} onHardsubTranslate={() => setHardsubOpen(true)} onSelect={handleSubtitleSelect} />
            </ControlMenu>
            <WatchSourceMenu meta={meta} file={file} stream={attachedAudio?.identity === startupIdentity ? attachedAudio.stream : null}
              guest={roomRole === "guest"} loading={loading} open={openMenu === "sources"} onOpen={setOpenMenu} onSource={switchPlaybackSource}
              onAudio={(track) => { void selectPlaybackAudio(track); }} />
            <ControlMenu name="quality" label={t("watch.page.qualityLabel", { label: qualityPresentation.label })} icon={<MonitorUp />} open={openMenu === "quality"} onOpen={setOpenMenu} onClose={() => setOpenMenu(null)}>
              {playbackMode === "auto" && measuredRendition && <div className="menu-title">当前版本采样码率约 {Math.round(measuredRendition.measured_kbps)} kbps</div>}
              <WatchQualityOptions mode={playbackMode} sourceHeight={Number(meta?.file.height || 0)}
                actualHeight={qualityPresentation.actualHeight} preparing={loading} profiles={profileLadder} options={qualityOptions}
                sourceAutoHeights={subtitleRenderMode === "burn" ? undefined : meta?.playback_profiles?.source_height_adaptive}
                manualHeight={playbackMode === "manual" ? quality : null}
                clientTranscode={{ enabled: preferences.player_client_transcode !== false,
                  editable: !isGuest && (user.is_admin || user.permissions.includes("playback.client_transcode")),
                  change: enabled => onPreferences({ player_client_transcode: enabled }) }}
                onMode={(mode) => { void selectPlaybackMode(mode); }} onQuality={(height) => { void switchQuality(height); }} />
            </ControlMenu>
            {roomRole !== "guest" && <ControlMenu name="speed" label={`倍速 ${speed}x`} icon={<Gauge />} open={openMenu === "speed"} onOpen={setOpenMenu} onClose={() => setOpenMenu(null)}>
              <div className="menu-title">{t("watch.page.speedTitle")}</div>
              {[0.75, 1, 1.25, 1.5, 2].map((value) => <button key={value} type="button" className={value === speed ? "selected" : ""} onClick={() => {
                setSpeed(value);
                if (videoRef.current) videoRef.current.playbackRate = value;
                setOpenMenu(null);
              }}><span>{value}x</span>{value === speed && <Check size={16} />}</button>)}
            </ControlMenu>}
            {fullscreen && danmuControls}
            <IconButton label={fullscreen ? "退出全屏" : "全屏"} onClick={toggleFullscreen}>{fullscreen ? <Minimize /> : <Maximize />}</IconButton>
          </div>
        </div>
        {!fullscreen && danmuControls}
        {/* 左列：播放器下方的作品信息卡与评论区。 */}
        <WatchMetadata meta={meta} catalogItem={catalogItem} currentEpisode={currentEpisode} episode={episode}
          fallbackCover={episodeMedia.data?.cover} isAdmin={user.is_admin} onRate={isGuest ? undefined : openBgmRate} />
        {!isGuest && watchComments}
        </div>
        {/* 右列与秒级进度渲染解耦：timeupdate 触发的 current 变化
            不在 memo 依赖里，React 会跳过整棵右列子树的 reconcile。 */}
        <WatchSidebar bangumiId={bangumiId} episode={episode} episodeKind={episodeKind} episodes={episodes} seriesEntries={seriesEntries}
          seriesKey={seriesKey} installmentLabel={installmentLabel} seriesInstallments={preferences.series_installments}
          roomRole={roomRole} roomId={roomRole === "host" ? roomId : ""} softFullscreen={softFullscreen} watchProgress={watchProgress}
          episodesReady={episodeMedia.data !== undefined && watchProgressReady}
          staffData={staff.data} staffError={staff.error} staffPending={staff.isPending} staffRefetch={staff.refetch}
          castData={cast.data} castError={cast.error} castPending={cast.isPending} castRefetch={cast.refetch}
          onPreferences={onPreferences} onSelectPerson={setSelectedPersonId} />
      </div>
      {contextMenuAnchor && <PlayerContextMenu anchor={contextMenuAnchor} onAction={handlePlayerMenuAction} onClose={() => setContextMenuAnchor(null)} exclude={isGuest ? ["history"] : undefined} />}
      {playerPanel === "color" && <VideoColorPanel settings={videoColor} onChange={setVideoColor} onClose={() => setPlayerPanel(null)} />}
      {playerPanel === "audio" && <AudioEffectsPanel settings={audioFx} onChange={setAudioFx} onClose={() => setPlayerPanel(null)} />}
      {playerPanel === "shortcuts" && <ShortcutsHelp onClose={() => setPlayerPanel(null)} />}
      {playerPanel === "history" && <UpdateHistoryPanel onClose={() => setPlayerPanel(null)} />}
      {playerPanel === "stats" && <VideoStatsPanel getVideo={() => videoRef.current} getHls={() => hlsRef.current ?? null} source={statsSource} mode={playbackMode} onClose={() => setPlayerPanel(null)} />}
      {selectedPersonId && <Modal title={t("watch.page.personModalTitle")} wide onClose={() => setSelectedPersonId(null)}>
        <PersonDetail personId={selectedPersonId} onNavigate={() => setSelectedPersonId(null)} />
      </Modal>}
      {bgmRateOpen && catalogItem?.bangumi_tv?.subject?.id ? <BgmRateDialog key={JSON.stringify([user.id, catalogItem.bangumi_tv.subject.id])} userId={user.id} subjectId={catalogItem.bangumi_tv.subject.id} title={meta?.title} onClose={() => setBgmRateOpen(false)} /> : null}
      {aiSubtitleOpen && canAiSubtitle ? <AiSubtitleDialog key={startupIdentity} episodeKind={episodeKind} bangumiId={bangumiId} episode={episode} file={file} onClose={() => setAiSubtitleOpen(false)} onSubtitleReady={(subtitleId) => { void handleAiSubtitleReady(subtitleId); }} onRefreshCatalog={async () => { await refreshSubtitleCatalog(); }} /> : null}
      {hardsubOpen && canHardsub ? <HardsubDialog key={startupIdentity} episodeKind={episodeKind} bangumiId={bangumiId} episode={episode} file={file} onClose={() => setHardsubOpen(false)} /> : null}
      {roomDialog && <WatchRoomDialog
        accountId={progressAccountId} bangumiId={bangumiId} episode={episode} currentEpisode={currentEpisode}
        roomId={roomId} roomInfo={roomInfo} roomMembers={roomMembers} roomRole={roomRole}
        roomName={roomName} roomBusy={roomBusy} roomError={roomError}
        onRoomNameChange={setRoomName} onCreateRoom={() => void createRoom()} onLeaveRoom={() => void leaveRoom()}
        onBrowseLibrary={() => { setRoomDialog(false); navigate("/library"); }}
        onSwitchAnime={switchRoomMedia}
        onClose={() => setRoomDialog(false)}
      />}
    </main>
  );
}
