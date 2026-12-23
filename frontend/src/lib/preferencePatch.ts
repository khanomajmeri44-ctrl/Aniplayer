/**
 * 偏好保存的语言防线（B1 全栈 i18n）。
 *
 * 三道防线：
 * 1. 会话代次（发送前 + 响应前双校验）：注销/401 登出/换号登录推进代次。
 *    A→注销→重新登录 A（账号 ID 相同）也拦下排队旧请求；当前安装版
 *    MutationCache 无 cancel()，代次是权威防线。迟到成功响应整体 no-op
 *    （不写查询缓存、不写设备快照、不更新确认值）。
 * 2. 服务端账号比对（跨标签页）：PATCH 携带 expected_user_id，服务端写入
 *    前与已认证账号比对，不匹配返回 code=preferences.account_mismatch 的
 *    409——本标签页缓存的旧身份（Cookie 已是新账号 B）也无法把 A 的语言
 *    写进 B。收到该 409：代次 +1、重取 auth，不登出、不写设备快照。
 * 3. 序号守卫（快速切换）：onSuccess 仅最新序号落缓存；旧请求失败 no-op
 *    （保留最新乐观态）；仅最新失败才重读服务端，重读也失败回退到
 *    「最近服务端确认值」（避免 invalidate 失败后乐观值滞留）。
 *
 * 保存成功判据（旧后端兼容）：响应回读 preferences.ui_language 与提交值
 * 一致才算账号持久化成功；不一致标记 device-only（设备级切换恒生效，
 * 界面如实提示，不误报成功）。
 */
import { useCallback, useEffect, useRef } from "react";
import { useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { ApiError, endpoints } from "./api";
import { i18nStore, isUiLocale, type UiLocale } from "../i18n";
import { bumpSessionEpoch, currentSessionEpoch } from "./sessionEpoch";
import type { Preferences } from "../types";

/** 发送前代次校验未通过：请求从未发出（A→注销→A/换号场景）。 */
export class StalePreferencePatch extends Error {
  constructor() {
    super("preference patch dropped: session epoch changed before send");
    this.name = "StalePreferencePatch";
  }
}

interface PatchVars {
  patch: Partial<Preferences>;
  epoch: number;
  seq: number;
  expectedUserId: string | undefined;
  language: UiLocale | undefined;
}

interface PreferencePatches {
  /** 乐观更新 + 防线齐备的偏好写入（替代裸 patchPreferences.mutate）。 */
  updatePrefs: (patch: Partial<Preferences>) => void;
  /** GET 响应驱动的账号语言校正（App 在 preferences.data 变化时调用）。 */
  applyServerLanguage: (value: unknown) => void;
}

export function usePreferencePatches(userId: string | undefined): PreferencePatches {
  const queryClient = useQueryClient();
  const seqRef = useRef(0);
  const pendingLanguageRef = useRef(0);
  const pendingEpochRef = useRef(currentSessionEpoch());
  const confirmedLanguageRef = useRef<UiLocale | null>(null);
  const prevUserIdRef = useRef(userId);

  useEffect(() => {
    if (prevUserIdRef.current === userId) return;
    prevUserIdRef.current = userId;
    pendingLanguageRef.current = 0;
    pendingEpochRef.current = currentSessionEpoch();
    confirmedLanguageRef.current = null;
    i18nStore.setLanguagePersistence("unknown");
  }, [userId]);

  const mutation = useMutation({
    mutationFn: async (vars: PatchVars) => {
      if (vars.epoch !== currentSessionEpoch()) throw new StalePreferencePatch();
      return endpoints.patchPreferences(vars.patch, vars.expectedUserId, { sessionEpoch: vars.epoch });
    },
    // 同会话内偏好 PATCH 串行提交：语言切换 ja→en 严格按用户操作顺序到达
    // 服务端（SQLite BEGIN IMMEDIATE 已保证写入原子，顺序由到达序决定）。
    scope: { id: `preferences-patch-${userId || "anonymous"}` },
    onSuccess: (data, vars) => {
      if (vars.epoch !== currentSessionEpoch()) return;
      if (vars.language && pendingEpochRef.current === vars.epoch) {
        pendingLanguageRef.current = Math.max(0, pendingLanguageRef.current - 1);
      }
      if (vars.seq !== seqRef.current) return;
      queryClient.setQueryData(["preferences"], data);
      if (!vars.language) return;
      if (data?.preferences?.ui_language === vars.language) {
        confirmedLanguageRef.current = vars.language;
        i18nStore.setLanguagePersistence("saved");
      } else {
        // 旧服务端忽略未知偏好键仍返回 ok:true：200 不能作为账号保存判据。
        i18nStore.setLanguagePersistence("device-only");
      }
    },
    onError: (error, vars) => {
      if (vars.epoch !== currentSessionEpoch()) return;
      if (vars.language && pendingEpochRef.current === vars.epoch) {
        pendingLanguageRef.current = Math.max(0, pendingLanguageRef.current - 1);
      }
      if (error instanceof ApiError && error.code === "preferences.account_mismatch") {
        pendingLanguageRef.current = 0;
        bumpSessionEpoch();
        pendingEpochRef.current = currentSessionEpoch();
        void queryClient.invalidateQueries({ queryKey: ["auth"] });
        return;
      }
      if (!vars.language) {
        if (vars.seq === seqRef.current) void queryClient.invalidateQueries({ queryKey: ["preferences"] });
        return;
      }
      if (vars.seq !== seqRef.current) return; // 旧请求失败：保留最新选择的乐观态。
      void (async () => {
        try {
          await refetchPreferences(queryClient);
        } catch {
          if (vars.epoch !== currentSessionEpoch() || vars.seq !== seqRef.current) return;
          const confirmed = confirmedLanguageRef.current;
          if (confirmed) {
            queryClient.setQueryData<{ ok?: boolean; preferences?: Preferences }>(["preferences"], (previous) => (
              previous ? { ...previous, preferences: { ...(previous.preferences || {}), ui_language: confirmed } } : previous
            ));
            if (i18nStore.locale !== confirmed) i18nStore.setLocale(confirmed);
          }
        }
      })();
    },
  });

  const updatePrefs = (patch: Partial<Preferences>) => {
    const epoch = currentSessionEpoch();
    const current = queryClient.getQueryData<{ preferences: Preferences }>(["preferences"]);
    queryClient.setQueryData(["preferences"], { ok: true, preferences: { ...(current?.preferences || {}), ...patch } });
    const language = "ui_language" in patch && isUiLocale(patch.ui_language) ? patch.ui_language : undefined;
    if (language) {
      if (pendingEpochRef.current !== epoch) {
        pendingEpochRef.current = epoch;
        pendingLanguageRef.current = 0;
      }
      pendingLanguageRef.current += 1;
      // 设备级切换恒生效（含设备快照）：账号保存失败也不回滚用户的当次选择
      // （旧后端 device-only 语义）。
      i18nStore.setLocale(language);
    }
    mutation.mutate({
      patch,
      epoch,
      seq: ++seqRef.current,
      expectedUserId: userId || undefined,
      language,
    });
  };

  const applyServerLanguage = useCallback((value: unknown) => {
    if (!isUiLocale(value)) return;
    if (pendingLanguageRef.current > 0 && pendingEpochRef.current === currentSessionEpoch()) return; // 在途更新期间不回跳。
    confirmedLanguageRef.current = value;
    i18nStore.setLanguagePersistence("saved");
    // 账号偏好校正（镜像 themeStore.load 的 persistLastSnapshot）。
    if (i18nStore.locale !== value) i18nStore.setLocale(value);
  }, []);

  return { updatePrefs, applyServerLanguage };
}

async function refetchPreferences(queryClient: QueryClient): Promise<void> {
  // 失败回读：以服务端为准回滚（fetchQuery 成功写入会驱动 App 的
  // applyServerLanguage 完成确认与应用）。
  await queryClient.fetchQuery({
    queryKey: ["preferences"],
    queryFn: () => endpoints.preferences(),
    staleTime: 0,
  });
}

/** App 接线：GET 响应中的账号语言校正（在途语言更新期间跳过）。 */
export function useServerLanguageSync(applyServerLanguage: (value: unknown) => void, serverLanguage: unknown): void {
  useEffect(() => {
    applyServerLanguage(serverLanguage);
  }, [applyServerLanguage, serverLanguage]);
}
