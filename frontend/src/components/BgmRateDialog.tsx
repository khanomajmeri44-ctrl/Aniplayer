import { useEffect, useEffectEvent, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { endpoints } from "../lib/api";
import { GlassButton, Modal } from "./Ui";
import { useT, type MessageKey } from "../i18n";

export type BgmInterest = "wish" | "do" | "collect" | "on_hold" | "dropped";

const INTERESTS: Array<{ value: BgmInterest; labelKey: MessageKey }> = [
  { value: "wish", labelKey: "detail.rate.interestWish" },
  { value: "do", labelKey: "detail.rate.interestDoing" },
  { value: "collect", labelKey: "detail.rate.interestDone" },
];

/** bgm.tv 条目评分弹窗: 1-10 星 + 收藏状态 + 短评, 以绑定的网页会话提交。
 *  未收藏时站点按所选收藏状态顺带创建收藏(与安卓 BgmRateDialog 同语义)。 */
export function BgmRateDialog({ userId, subjectId, title, onClose }: { userId: string; subjectId: number; title?: string; onClose: () => void }) {
  const t = useT();
  const [rating, setRating] = useState(0);
  const [interest, setInterest] = useState<BgmInterest>("collect");
  const [comment, setComment] = useState("");
  const [done, setDone] = useState(false);
  const submit = useMutation({
    mutationFn: () => endpoints.bgmRateSubject(subjectId, rating, comment.trim(), interest, userId),
    onSuccess: () => {
      setDone(true);
    },
  });
  const closeAfterSuccess = useEffectEvent(onClose);
  useEffect(() => {
    if (!done) return;
    const timer = window.setTimeout(() => closeAfterSuccess(), 700);
    return () => window.clearTimeout(timer);
  }, [done]);
  return <Modal title={t("detail.rate.title", { title: title || t("detail.rate.fallbackTitle") })} onClose={onClose}>
    <div className="bgm-rate-dialog">
      <div className="bgm-rate-stars" role="radiogroup" aria-label={t("detail.rate.starsAria")}>
        {Array.from({ length: 10 }, (_, index) => index + 1).map((value) => (
          <button key={value} type="button" role="radio" aria-checked={rating === value} className={value <= rating ? "on" : ""} onClick={() => setRating(value)} title={t("detail.rate.starN", { n: value })}>{value}</button>
        ))}
      </div>
      <div className="bgm-rate-interest" role="radiogroup" aria-label={t("detail.rate.interestAria")}>
        {INTERESTS.map((item) => (
          <button key={item.value} type="button" role="radio" aria-checked={interest === item.value} className={interest === item.value ? "on" : ""} onClick={() => setInterest(item.value)}>{t(item.labelKey)}</button>
        ))}
      </div>
      <textarea value={comment} maxLength={500} rows={3} placeholder={t("detail.rate.commentPlaceholder")} onChange={(event) => setComment(event.target.value)} />
      {submit.error && <p className="form-error" role="alert">{submit.error instanceof Error ? submit.error.message : String(submit.error)}</p>}
      {done && <p className="success-note" role="status">{t("detail.rate.done")}</p>}
      <div className="sheet-actions">
        <GlassButton onClick={onClose}>{t("detail.rate.cancel")}</GlassButton>
        <GlassButton className="primary" disabled={rating <= 0 || submit.isPending || done} onClick={() => submit.mutate()}>{submit.isPending ? t("detail.rate.submitting") : t("detail.rate.submit")}</GlassButton>
      </div>
    </div>
  </Modal>;
}
