import { useRef, useState } from "react";
import { GlassButton, Modal } from "../../components/Ui";
import { useT } from "../../i18n";

export default function DanmuLoginDialog({
  loggedIn, updateAccount, onClose,
}: { loggedIn: boolean; updateAccount: (token?: string) => Promise<void>; onClose: () => void }) {
  const t = useT();
  const [value, setValue] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const submitting = useRef(false);

  const submit = async () => {
    const token = value.trim();
    if (submitting.current || (!loggedIn && !token)) return;
    submitting.current = true;
    setPending(true);
    setError("");
    try {
      await updateAccount(loggedIn ? undefined : token);
      onClose();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t("watch.dmulogin.connectFailed"));
    } finally {
      submitting.current = false;
      setPending(false);
    }
  };

  return <Modal className="danmu-login-dialog" title={loggedIn ? t("watch.dmulogin.titleConnected") : t("watch.dmulogin.titleLogin")} onClose={onClose} closeDisabled={pending}>
    <form className="danmu-login-form" onSubmit={event => { event.preventDefault(); void submit(); }}>
      {loggedIn ? <p>{t("watch.dmulogin.connected")}</p> : <>
        <p>{t("watch.dmulogin.tokenHint")}</p>
        <label className="settings-field">{t("watch.dmulogin.tokenLabel")}
          <input type="password" autoComplete="off" autoCapitalize="off" spellCheck={false} maxLength={4096}
            value={value} disabled={pending} onChange={event => setValue(event.target.value)} required />
        </label>
      </>}
      {error && <p className="danmu-send-note error" role="alert">{error}</p>}
      <GlassButton type="submit" disabled={pending || (!loggedIn && !value.trim())}>
        {pending ? t("watch.dmulogin.processing") : loggedIn ? t("watch.dmulogin.disconnect") : t("watch.dmulogin.connect")}
      </GlassButton>
    </form>
  </Modal>;
}
