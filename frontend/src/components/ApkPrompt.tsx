import { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import { endpoints } from "../lib/api";
import { hasPromptedToday, isAndroidBrowserUA, markPromptedToday } from "../lib/apkPrompt";
import type { AppRelease } from "../types";
import { useT } from "../i18n";
import { GlassButton, Modal } from "./Ui";

/** 安卓手机浏览器每日首次访问: 询问是否下载最新安卓客户端。
 * WebView(App 内)不弹; 弹过/拒绝当天不再打扰; 播放页不弹。 */
export default function ApkPrompt({ authenticated }: { authenticated: boolean }) {
  const t = useT();
  const { pathname } = useLocation();
  const [latest, setLatest] = useState<AppRelease | null>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!authenticated) return;
    if (typeof navigator === "undefined" || !isAndroidBrowserUA(navigator.userAgent)) return;
    if (hasPromptedToday(typeof localStorage === "undefined" ? null : localStorage)) return;
    let cancelled = false;
    endpoints.appLatest()
      .then((data) => {
        if (cancelled) return;
        const release = data.latest;
        if (!release || release.variant !== "release") return;
        markPromptedToday(typeof localStorage === "undefined" ? null : localStorage);
        // 稍作延迟, 避开首屏数据竞争, 也让"进站即弹"缓和一些。
        window.setTimeout(() => { if (!cancelled) { setLatest(release); setOpen(true); } }, 900);
      })
      .catch(() => { /* 无可用版本或权限不足: 静默跳过。 */ });
    return () => { cancelled = true; };
  }, [authenticated]);

  if (!open || !latest || pathname === "/watch") return null;
  const sizeMb = Math.max(1, Math.round(latest.size / 1024 / 1024));
  const note = latest.notes.replace(/[#*`>\][]/g, "").replace(/\s+/g, " ").trim().slice(0, 90);
  return (
    <Modal title={t("set.apk.title")} onClose={() => setOpen(false)}>
      <div className="apk-prompt">
        <img src="/static/app-icon-64.png" alt="" />
        <p>{t("set.apk.body")}</p>
        <small>{t("set.apk.versionInfo", { version: latest.version, size: sizeMb })}{note ? ` · ${note}` : ""}</small>
        <div className="sheet-actions">
          <GlassButton onClick={() => setOpen(false)}>{t("set.apk.later")}</GlassButton>
          <GlassButton className="primary" onClick={() => { window.location.href = latest.download_url; setOpen(false); }}>{t("set.apk.download", { version: latest.version })}</GlassButton>
        </div>
      </div>
    </Modal>
  );
}
