import { lazy, Suspense, useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Gift, KeyRound, Languages, LogIn, Mail, QrCode, UserRound } from "lucide-react";
import type { AuthState } from "../types";
import { endpoints } from "../lib/api";
import { GlassButton } from "../components/Ui";
import { UI_LOCALES, i18nStore, localeShortName, useLocale, useT } from "../i18n";

// qrcode 生成库只服务扫码登录，按需加载以免拖慢首屏关键路径。
const QrLoginPanel = lazy(() => import("../components/QrLoginPanel").then((module) => ({ default: module.QrLoginPanel })));

export default function LoginPage({
  state,
  onSubmit,
  onQrAuthenticated,
  onRegistered,
  onGuestLogin,
}: {
  state: AuthState;
  onSubmit: (username: string, password: string, setup: boolean) => Promise<void>;
  onQrAuthenticated: () => Promise<void>;
  onRegistered?: () => Promise<void>;
  onGuestLogin: () => Promise<void>;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [qrMode, setQrMode] = useState(false);
  // 邮箱验证码登录(仅已绑定邮箱的账户; 首次创建管理员时不提供)。
  const [codeMode, setCodeMode] = useState(false);
  // 邀请码注册(邀请码 + 邮箱验证码 + 用户名密码; 权限随码带入)。
  const [registerMode, setRegisterMode] = useState(false);
  const [inviteCode, setInviteCode] = useState("");
  const [regEmail, setRegEmail] = useState("");
  const [regCode, setRegCode] = useState("");
  const [regUsername, setRegUsername] = useState("");
  const [regPassword, setRegPassword] = useState("");
  const [regCountdown, setRegCountdown] = useState(0);
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [countdown, setCountdown] = useState(0);
  const setup = !state.initialized;
  const guestStatus = useQuery({
    queryKey: ["auth-guest-status"],
    queryFn: endpoints.guestStatus,
    enabled: !setup,
    retry: false,
    staleTime: 15_000,
  });
  const guestEnabled = guestStatus.data?.enabled === true;
  // 登录页语言切换（B1）：未登录无账号偏好可写，仅切换设备级快照。
  const t = useT();
  const locale = useLocale();
  useEffect(() => {
    if (countdown <= 0) return undefined;
    const timer = window.setTimeout(() => setCountdown((value) => value - 1), 1000);
    return () => window.clearTimeout(timer);
  }, [countdown]);
  useEffect(() => {
    if (regCountdown <= 0) return undefined;
    const timer = window.setTimeout(() => setRegCountdown((value) => value - 1), 1000);
    return () => window.clearTimeout(timer);
  }, [regCountdown]);

  const languageToggle = (
    <div className="auth-language-switch" role="group" aria-label={t("login.language.label")}>
      <Languages size={15} aria-hidden />
      {UI_LOCALES.map((entry) => (
        <button
          key={entry}
          type="button"
          aria-pressed={entry === locale}
          className={entry === locale ? "active" : ""}
          onClick={() => i18nStore.setLocale(entry)}
          title={t("login.language.label")}
        >
          {localeShortName(entry)}
        </button>
      ))}
    </div>
  );

  if (qrMode && !setup) return <main className="auth-page">{languageToggle}<section className="auth-panel qr-auth-panel"><Suspense fallback={<div className="qr-login-state"><span className="pulse-dot" />{t("login.qrLoading")}</div>}><QrLoginPanel onAuthenticated={onQrAuthenticated} onBack={() => setQrMode(false)} /></Suspense></section></main>;

  const submitGuest = async () => {
    setBusy(true); setError("");
    try { await onGuestLogin(); }
    catch (err) { setError(err instanceof Error ? err.message : String(err)); }
    finally { setBusy(false); }
  };
  const submitRegister = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true); setError("");
    try {
      await endpoints.registerWithInvite({
        invite_code: inviteCode.trim(), email: regEmail.trim(), code: regCode.trim(),
        username: regUsername.trim(), password: regPassword,
      });
      await (onRegistered ? onRegistered() : onQrAuthenticated());
    } catch (err) { setError(err instanceof Error ? err.message : String(err)); } finally { setBusy(false); }
  };
  const sendRegisterCode = async () => {
    setBusy(true); setError("");
    try {
      const result = await endpoints.sendRegisterEmailCode(inviteCode.trim(), regEmail.trim());
      setRegCountdown(result.cooldown || 60);
    } catch (err) { setError(err instanceof Error ? err.message : String(err)); } finally { setBusy(false); }
  };
  const submitCode = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true); setError("");
    try {
      await endpoints.loginWithEmailCode(email.trim(), code.trim());
      await onQrAuthenticated();
    } catch (err) { setError(err instanceof Error ? err.message : String(err)); } finally { setBusy(false); }
  };
  const sendCode = async () => {
    setBusy(true); setError("");
    try {
      const result = await endpoints.sendLoginEmailCode(email.trim());
      setCountdown(result.cooldown || 60);
    } catch (err) { setError(err instanceof Error ? err.message : String(err)); } finally { setBusy(false); }
  };

  return (
    <main className="auth-page">
      {languageToggle}
      <section className="auth-panel">
        <img src="/static/monitor-hero.png" alt="" />
        <div className="eyebrow">AniPlayer · Private Sync Board</div>
        <h1>{setup ? t("login.setupTitle") : t("login.welcomeTitle")}</h1>
        <p>{setup ? t("login.setupDesc") : t("login.welcomeDesc")}</p>
        {!setup && registerMode ? (
          <form onSubmit={submitRegister}>
            <label><Gift size={18} /><input required placeholder={t("login.inviteCode")} value={inviteCode} onChange={(event) => setInviteCode(event.target.value)} /></label>
            <label><Mail size={18} /><input required type="email" autoComplete="email" placeholder={t("login.email")} value={regEmail} onChange={(event) => setRegEmail(event.target.value)} /></label>
            <label className="code-login-row"><KeyRound size={18} /><input required autoComplete="one-time-code" inputMode="numeric" placeholder={t("login.code6")} maxLength={6} value={regCode} onChange={(event) => setRegCode(event.target.value.replace(/\D/g, ""))} /><button type="button" className="code-login-send" disabled={busy || regCountdown > 0 || !inviteCode.trim() || !regEmail.trim()} onClick={sendRegisterCode}>{regCountdown > 0 ? t("login.resendIn", { seconds: regCountdown }) : t("login.getCode")}</button></label>
            <label><UserRound size={18} /><input required autoComplete="username" placeholder={t("login.usernameMin")} value={regUsername} onChange={(event) => setRegUsername(event.target.value)} /></label>
            <label><KeyRound size={18} /><input required minLength={8} type="password" autoComplete="new-password" placeholder={t("login.passwordMin")} value={regPassword} onChange={(event) => setRegPassword(event.target.value)} /></label>
            {error && <div className="form-error">{error}</div>}
            <GlassButton className="primary" disabled={busy}><LogIn size={18} />{busy ? t("login.registering") : t("login.registerAndEnter")}</GlassButton>
          </form>
        ) : setup || codeMode ? (
          <form onSubmit={codeMode ? submitCode : async (event) => {
            event.preventDefault(); setBusy(true); setError("");
            try { await onSubmit(username, password, setup); } catch (err) { setError(err instanceof Error ? err.message : String(err)); } finally { setBusy(false); }
          }}>
            {codeMode && <>
              <label><Mail size={18} /><input required autoComplete="email" placeholder={t("login.boundEmail")} value={email} onChange={(event) => setEmail(event.target.value)} /></label>
              <label className="code-login-row"><KeyRound size={18} /><input required autoComplete="one-time-code" inputMode="numeric" placeholder={t("login.code6")} maxLength={6} value={code} onChange={(event) => setCode(event.target.value.replace(/\D/g, ""))} /><button type="button" className="code-login-send" disabled={busy || countdown > 0 || !email.trim()} onClick={sendCode}>{countdown > 0 ? t("login.resendIn", { seconds: countdown }) : t("login.getCode")}</button></label>
            </>}
            {setup && <>
              <label><UserRound size={18} /><input required autoComplete="username" placeholder={t("login.username")} value={username} onChange={(event) => setUsername(event.target.value)} /></label>
              <label><KeyRound size={18} /><input required minLength={8} type="password" autoComplete="new-password" placeholder={t("login.password")} value={password} onChange={(event) => setPassword(event.target.value)} /></label>
            </>}
            {error && <div className="form-error">{error}</div>}
            <GlassButton className="primary" disabled={busy}><LogIn size={18} />{busy ? t("login.wait") : setup ? t("login.createAndEnter") : codeMode ? t("login.codeSignIn") : t("login.signIn")}</GlassButton>
          </form>
        ) : (
          <form onSubmit={async (event) => {
            event.preventDefault(); setBusy(true); setError("");
            try { await onSubmit(username, password, setup); } catch (err) { setError(err instanceof Error ? err.message : String(err)); } finally { setBusy(false); }
          }}>
            <label><UserRound size={18} /><input required autoComplete="username" placeholder={t("login.username")} value={username} onChange={(event) => setUsername(event.target.value)} /></label>
            <label><KeyRound size={18} /><input required minLength={8} type="password" autoComplete="current-password" placeholder={t("login.password")} value={password} onChange={(event) => setPassword(event.target.value)} /></label>
            {error && <div className="form-error">{error}</div>}
            <GlassButton className="primary" disabled={busy}><LogIn size={18} />{busy ? t("login.wait") : t("login.signIn")}</GlassButton>
          </form>
        )}
        {!setup && (
          <>
            {guestEnabled && !registerMode && (
              <button className="qr-login-switch guest-login-switch" type="button" disabled={busy} onClick={submitGuest}>
                <UserRound />{busy ? t("login.entering") : t("login.guestSignIn")}
              </button>
            )}
            {registerMode ? (
              <>
                <button className="qr-login-switch" type="button" onClick={() => { setRegisterMode(false); setCodeMode(true); setError(""); }}><Mail />{t("login.useEmailCode")}</button>
                <button className="qr-login-switch" type="button" onClick={() => { setRegisterMode(false); setCodeMode(false); setError(""); }}><UserRound />{t("login.usePassword")}</button>
              </>
            ) : (
              <>
                <button className="qr-login-switch" type="button" onClick={() => { setCodeMode((value) => !value); setRegisterMode(false); setError(""); }}>
                  <Mail />{codeMode ? t("login.usePassword") : t("login.useEmailCode")}
                </button>
                <button className="qr-login-switch" type="button" onClick={() => { setRegisterMode(true); setCodeMode(false); setError(""); }}><Gift />{t("login.useInvite")}</button>
                {!codeMode && <button className="qr-login-switch" type="button" onClick={() => setQrMode(true)}><QrCode />{t("login.useQr")}</button>}
              </>
            )}
          </>
        )}
      </section>
    </main>
  );
}
