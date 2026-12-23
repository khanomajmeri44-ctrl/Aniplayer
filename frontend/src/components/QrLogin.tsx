import { SettingsHint } from "./SettingsHint";
import { useCallback, useEffect, useRef, useState } from "react";
import type { IScannerControls } from "@zxing/browser";
import { Camera, CheckCircle2, ImageUp, LoaderCircle, LogIn, QrCode, ScanLine, ShieldCheck } from "lucide-react";
import { endpoints } from "../lib/api";
import type { QrLoginCredentials, QrLoginStatus } from "../types";
import { GlassButton, Modal } from "./Ui";
import { useT, tNow } from "../i18n";

const TICKET_PATTERN = /^[A-Za-z0-9_-]{20,64}$/;
const SECRET_PATTERN = /^[A-Za-z0-9_-]{32,96}$/;
const QR_LOGIN_KIND = "ab-monitor-login";
const QR_LOGIN_VERSION = "1";

export function buildQrLoginPayload(credentials: QrLoginCredentials, origin = window.location.origin): string {
  const url = new URL("/qr-login", origin);
  url.hash = new URLSearchParams({
    type: QR_LOGIN_KIND,
    v: QR_LOGIN_VERSION,
    ticket: credentials.ticket,
    secret: credentials.secret,
  }).toString();
  return url.toString();
}

export function parseQrLoginPayload(value: string, origin = window.location.origin): QrLoginCredentials {
  // Kept for callers that still pass the scanning origin. Tickets are validated
  // by their one-time server secret, so LAN/public host aliases are equivalent.
  void origin;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error(tNow("detail.qr.badFormat"));
  }
  const params = new URLSearchParams(url.hash.replace(/^#/, ""));
  if (
    !["http:", "https:"].includes(url.protocol)
    || url.pathname.replace(/\/+$/, "") !== "/qr-login"
    || params.get("type") !== QR_LOGIN_KIND
    || params.get("v") !== QR_LOGIN_VERSION
  ) {
    throw new Error(tNow("detail.qr.notAniPlayer"));
  }
  const ticket = params.get("ticket") || "";
  const secret = params.get("secret") || "";
  if (!TICKET_PATTERN.test(ticket) || !SECRET_PATTERN.test(secret)) {
    throw new Error(tNow("detail.qr.incomplete"));
  }
  return { ticket, secret };
}

function QrApproval({
  credentials,
  onDone,
}: {
  credentials: QrLoginCredentials;
  onDone?: () => void;
}) {
  const [info, setInfo] = useState<QrLoginStatus | null>(null);
  const [busy, setBusy] = useState(true);
  const [approved, setApproved] = useState(false);
  const [error, setError] = useState("");
  const t = useT();
  useEffect(() => {
    let active = true;
    endpoints.inspectQrLogin(credentials)
      .then((value) => active && setInfo(value))
      .catch((reason) => active && setError(reason instanceof Error ? reason.message : String(reason)))
      .finally(() => active && setBusy(false));
    return () => { active = false; };
  }, [credentials]);
  const approve = async () => {
    setBusy(true);
    setError("");
    try {
      await endpoints.approveQrLogin(credentials);
      setApproved(true);
      window.setTimeout(() => onDone?.(), 900);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };
  if (approved) return <div className="qr-approved"><CheckCircle2 /><h3>{t("detail.qr.approvedTitle")}</h3><p>{t("detail.qr.approvedBody")}</p></div>;
  return <div className="qr-approval">
    <div className="qr-device-icon"><LogIn /></div>
    <div><h3>{t("detail.qr.approveQuestion")}</h3><p>{info?.device || (busy ? t("detail.qr.checkingDevice") : t("detail.qr.unknownDevice"))}</p></div>
    <div className="qr-security-note"><ShieldCheck />{t("detail.qr.securityNote")}</div>
    {error && <div className="form-error">{error}</div>}
    <GlassButton className="primary" disabled={busy || !info} onClick={() => void approve()}>{busy ? <LoaderCircle className="spin" /> : <CheckCircle2 />}{t("detail.qr.confirmLogin")}</GlassButton>
  </div>;
}

export function QrScannerModal({ onClose }: { onClose: () => void }) {
  const video = useRef<HTMLVideoElement>(null);
  const controls = useRef<IScannerControls | null>(null);
  const locked = useRef(false);
  const [credentials, setCredentials] = useState<QrLoginCredentials | null>(null);
  const [error, setError] = useState("");
  const t = useT();

  const accept = useCallback((text: string) => {
    if (locked.current) return;
    try {
      const parsed = parseQrLoginPayload(text);
      locked.current = true;
      controls.current?.stop();
      setCredentials(parsed);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  }, []);

  useEffect(() => {
    if (credentials || !video.current) return;
    let disposed = false;
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setError(t("detail.qr.httpsRequired"));
      return;
    }
    import("@zxing/browser").then(async ({ BrowserQRCodeReader }) => {
      if (disposed || !video.current) return;
      const reader = new BrowserQRCodeReader(undefined, { delayBetweenScanAttempts: 180 });
      try {
        const created = await reader.decodeFromConstraints(
          { audio: false, video: { facingMode: { ideal: "environment" } } },
          video.current,
          (result) => {
            if (result) accept(result.getText());
          },
        );
        // The modal can close before camera permission resolves. Stopping the
        // late controls prevents an orphaned camera stream.
        if (disposed) {
          created.stop();
          return;
        }
        controls.current = created;
      } catch (reason) {
        if (!disposed) setError(reason instanceof Error ? reason.message : t("detail.qr.cameraFailed"));
      }
    }).catch((reason) => setError(reason instanceof Error ? reason.message : t("detail.qr.scannerFailed")));
    return () => {
      disposed = true;
      controls.current?.stop();
      controls.current = null;
    };
  }, [accept, credentials, t]);

  const scanImage = async (file: File | null) => {
    if (!file) return;
    setError("");
    const url = URL.createObjectURL(file);
    try {
      const { BrowserQRCodeReader } = await import("@zxing/browser");
      const result = await new BrowserQRCodeReader().decodeFromImageUrl(url);
      accept(result.getText());
    } catch {
      setError(t("detail.qr.noQrInImage"));
    } finally {
      URL.revokeObjectURL(url);
    }
  };

  return <Modal title={credentials ? t("detail.qr.confirmModeTitle") : t("detail.qr.scanModeTitle")} onClose={onClose}>
    {credentials ? <QrApproval credentials={credentials} onDone={onClose} /> : <div className="qr-scanner">
      <div className="qr-camera">
        <video ref={video} muted playsInline />
        <span><i /><i /><i /><i /></span>
        <small><ScanLine />{t("detail.qr.frameHint")}</small>
      </div>
      {error && <div className="form-error">{error}</div>}
      <label className="glass-button qr-image-picker"><ImageUp />{t("detail.qr.pickImage")}<input hidden type="file" accept="image/*" onChange={(event) => void scanImage(event.target.files?.[0] || null)} /></label>
    </div>}
  </Modal>;
}

export function QrLoginProfileCard() {
  const t = useT();
  const [scanner, setScanner] = useState(false);
  return <>
    <div id="profile-qr" className="qr-profile-card settings-anchor-block">
      <span><Camera /></span>
      <div><h3>{t("detail.qr.profileTitle")}<SettingsHint label={t("detail.qr.profileTitle")}>{t("detail.qr.profileBody")}</SettingsHint></h3></div>
      <GlassButton className="primary" onClick={() => setScanner(true)}><ScanLine />{t("detail.qr.scanAction")}</GlassButton>
    </div>
    {scanner && <QrScannerModal onClose={() => setScanner(false)} />}
  </>;
}

export function QrApprovePage() {
  const t = useT();
  const [credentials] = useState<QrLoginCredentials | null>(() => {
    try {
      return parseQrLoginPayload(window.location.href);
    } catch {
      return null;
    }
  });
  useEffect(() => {
    window.history.replaceState(null, "", "/qr-login");
  }, []);
  return <section className="page qr-approve-page">
    <div className="glass-surface qr-approve-shell">
      {credentials ? <QrApproval credentials={credentials} /> : <div className="qr-approved"><QrCode /><h3>{t("detail.qr.invalidTitle")}</h3><p>{t("detail.qr.invalidBody")}</p></div>}
    </div>
  </section>;
}
