import { useEffect, useRef, useState } from "react";
import QRCode from "qrcode";
import { CheckCircle2, LoaderCircle, QrCode, RefreshCw, ShieldCheck } from "lucide-react";
import { endpoints } from "../lib/api";
import type { QrLoginTicket } from "../types";
import { GlassButton } from "./Ui";
import { useT } from "../i18n";
import { buildQrLoginPayload } from "./QrLogin";

// 扫码登录面板单独成块：qrcode 生成库较重，只在用户真正进入扫码模式时加载。
export function QrLoginPanel({
  onAuthenticated,
  onBack,
}: {
  onAuthenticated: () => Promise<void>;
  onBack: () => void;
}) {
  const t = useT();
  const [ticket, setTicket] = useState<QrLoginTicket | null>(null);
  const [qrImage, setQrImage] = useState("");
  const [seconds, setSeconds] = useState(0);
  const [state, setState] = useState<"loading" | "pending" | "approved" | "expired" | "error">("loading");
  const [error, setError] = useState("");
  const generation = useRef(0);

  const start = async () => {
    const current = ++generation.current;
    setState("loading");
    setError("");
    setQrImage("");
    if (ticket) void endpoints.cancelQrLogin(ticket).catch(() => undefined);
    try {
      const created = await endpoints.startQrLogin();
      const image = await QRCode.toDataURL(buildQrLoginPayload(created), {
        errorCorrectionLevel: "M",
        margin: 2,
        width: 320,
        color: { dark: "#173554", light: "#f8fdffff" },
      });
      if (generation.current !== current) return;
      setTicket(created);
      setQrImage(image);
      setSeconds(Math.max(0, Math.ceil(created.expires_at - Date.now() / 1000)));
      setState("pending");
    } catch (reason) {
      if (generation.current !== current) return;
      setError(reason instanceof Error ? reason.message : String(reason));
      setState("error");
    }
  };

  useEffect(() => {
    void start();
    return () => {
      generation.current += 1;
    };
    // The panel is mounted only after an explicit user action.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!ticket || state !== "pending") return;
    let stopped = false;
    let timer = 0;
    const poll = async () => {
      if (stopped) return;
      try {
        const result = await endpoints.exchangeQrLogin(ticket);
        if (stopped) return;
        if (result.state === "authenticated") {
          setState("approved");
          await onAuthenticated();
          return;
        }
      } catch (reason) {
        if (stopped) return;
        setError(reason instanceof Error ? reason.message : String(reason));
        setState("expired");
        return;
      }
      timer = window.setTimeout(poll, 1500);
    };
    timer = window.setTimeout(poll, 600);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [onAuthenticated, state, ticket]);

  useEffect(() => {
    if (!ticket || state !== "pending") return;
    const timer = window.setInterval(() => {
      const remaining = Math.max(0, Math.ceil(ticket.expires_at - Date.now() / 1000));
      setSeconds(remaining);
      if (!remaining) {
        setState("expired");
        setError(t("detail.qrPanel.expiredRefresh"));
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [state, ticket, t]);

  useEffect(() => () => {
    if (ticket) {
      void fetch("/api/v1/auth/qr/cancel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ticket: ticket.ticket, secret: ticket.secret }),
        credentials: "same-origin",
        keepalive: true,
      }).catch(() => undefined);
    }
  }, [ticket]);

  return (
    <div className="qr-login-panel">
      <div className="qr-login-heading">
        <span><QrCode /></span>
        <div><h2>{t("detail.qrPanel.title")}</h2><p>{t("detail.qrPanel.body")}</p></div>
      </div>
      <div className={`qr-code-shell ${state}`}>
        {qrImage && state !== "loading" ? <img src={qrImage} alt={t("detail.qrPanel.qrAlt")} /> : <LoaderCircle className="spin" />}
        {state === "approved" && <i><CheckCircle2 /></i>}
      </div>
      {state === "pending" && <div className="qr-login-state"><span className="pulse-dot" />{t("detail.qrPanel.waitingConfirm", { seconds })}</div>}
      {state === "approved" && <div className="success-note">{t("detail.qrPanel.approved")}</div>}
      {(state === "error" || state === "expired") && <div className="form-error">{error || t("detail.qrPanel.unavailable")}</div>}
      <div className="qr-login-actions">
        <GlassButton type="button" onClick={onBack}>{t("detail.qrPanel.backToPassword")}</GlassButton>
        {(state === "error" || state === "expired") && <GlassButton type="button" className="primary" onClick={() => void start()}><RefreshCw />{t("detail.qrPanel.refreshQr")}</GlassButton>}
      </div>
      <small><ShieldCheck />{t("detail.qrPanel.trustNote")}</small>
    </div>
  );
}
