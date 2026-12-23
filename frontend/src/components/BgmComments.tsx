import { useMutation, useQuery } from "@tanstack/react-query";
import DOMPurify from "dompurify";
import { MessageSquare, Reply, Send, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { endpoints } from "../lib/api";
import { bgmCommentPlainText, bgmDirectImageFallback, buildReplyQuote, parseBgmEpComments, proxiedBgmImageUrl, selectBgmEpisodeId, type BgmComment } from "../lib/bgmComments";
import { GlassButton } from "./Ui";
import { useT } from "../i18n";
import { deferBgmCommentImages } from "../lib/bgmCommentImages";

// 浏览器端权威净化: 解析层的正则预过滤只是纵深防御的一层 (节点测试环境无
// DOM), 渲染前必须再过 DOMPurify 白名单, 关闭 mXSS / 实体编码变体一类绕过
// (VULN-027)。style 属性一并禁用, 消除评论区内 CSS 注入与覆盖层仿冒。
const bgmPurify = typeof window === "undefined" ? null : DOMPurify(window);
if (bgmPurify) {
  bgmPurify.addHook("afterSanitizeAttributes", (node) => {
    if (node.tagName === "A" && node.getAttribute("target") === "_blank") {
      node.setAttribute("rel", "noreferrer");
    }
    for (const attribute of ["href", "src"]) {
      const value = node.getAttribute(attribute);
      if (typeof value !== "string") continue;
      const trimmed = value.trim();
      if (trimmed.startsWith("//")) node.setAttribute(attribute, `https:${trimmed}`);
      else if (trimmed.startsWith("/") && !trimmed.startsWith("/api/")) node.setAttribute(attribute, `https://bgm.tv${trimmed}`);
    }
  });
}

/** 自己刚发表的评论先乐观置顶显示；刷新结果里出现同文评论后由真实记录接管。 */
type OwnPendingComment = { at: number; replyTo: string; text: string; html: string };

function renderOwnCommentHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/\r?\n/g, "<br />");
}
function sanitizeBgmCommentHtml(html: string): string {
  // 净化器不可用时 fail-close 返回空串: 浏览器环境 bgmPurify 恒存在,
  // 该分支只会在异常初始化时走到, 放行原文与 VULN-027 的语义相悖
  // (安全扫描 2026-10-26 SEC-FE-01)。
  if (!bgmPurify) return "";
  return bgmPurify.sanitize(html, { FORBID_TAGS: ["style"], FORBID_ATTR: ["style"] });
}

/** bgm.tv 章节评论区（与安卓端同一服务端代理与解析契约）。 */
export function BgmComments({ userId, subjectId, episode, episodeName, episodeOriginalName, episodeKind = "tv", disabled }: {
  userId: string;
  subjectId?: number;
  episode: number;
  episodeKind?: "tv" | "sp";
  episodeName?: string;
  episodeOriginalName?: string;
  /** 一起看访客等场景：评论属于个人操作，由房主端控制。 */
  disabled?: boolean;
}) {
  const episodesQuery = useQuery({
    queryKey: ["bgm-episodes", subjectId],
    queryFn: () => endpoints.bgmEpisodes(subjectId as number),
    enabled: Boolean(subjectId && subjectId > 0),
    staleTime: 60 * 60_000,
  });
  const rows = episodesQuery.data?.data || [];
  const epId = episodesQuery.data ? selectBgmEpisodeId(rows, episode, episodeOriginalName, episodeName, episodeKind) : 0;

  // Isolate draft, confirmation and optimistic updates even if the provider
  // resolves a different chapter for the same local route after a refresh.
  return <CommentThread key={JSON.stringify([userId, subjectId, episodeKind, episode, epId])}
    userId={userId} subjectId={subjectId} epId={epId} episodesQuery={episodesQuery} disabled={disabled} />;
}

function CommentThread({ userId, subjectId, epId, episodesQuery, disabled }: {
  userId: string;
  subjectId?: number;
  epId: number;
  episodesQuery: Pick<import("@tanstack/react-query").UseQueryResult<Awaited<ReturnType<typeof endpoints.bgmEpisodes>>>, "isLoading" | "error" | "data" | "refetch">;
  disabled?: boolean;
}) {
  const [reloadTick, setReloadTick] = useState(0);
  const [composerText, setComposerText] = useState("");
  const [replyTo, setReplyTo] = useState<BgmComment | null>(null);
  const [pendingDelete, setPendingDelete] = useState<BgmComment | null>(null);
  const [actionError, setActionError] = useState("");
  const [ownRecent, setOwnRecent] = useState<OwnPendingComment | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const t = useT();

  const commentsQuery = useQuery({
    queryKey: ["bgm-comments", userId, epId, reloadTick],
    queryFn: () => endpoints.bgmComments(epId, userId),
    enabled: epId > 0,
    staleTime: 5 * 60_000,
    // 发表/删除后按新 reloadTick 重取期间保留旧列表：否则数据被清成
    // pending，评论区整体消失再弹回（闪烁 bug 的直接来源）。但换集必须
    // 丢弃上一集的列表，否则会把别的章节评论显示到当前集。
    placeholderData: (previous, previousQuery) => previousQuery?.queryKey[1] === userId && previousQuery.queryKey[2] === epId ? previous : undefined,
  });
  const sessionQuery = useQuery({
    queryKey: ["bgm-session", userId],
    queryFn: () => endpoints.bgmSession(userId),
    staleTime: 10 * 60_000,
  });
  const bound = sessionQuery.data?.bound === true;
  const comments = useMemo(
    () => (commentsQuery.data ? parseBgmEpComments(commentsQuery.data.html, commentsQuery.data.erasable)
      .map(comment => ({ ...comment, html: deferBgmCommentImages(sanitizeBgmCommentHtml(comment.html)) })) : []),
    [commentsQuery.data],
  );
  // bgm 按楼层升序返回；B 站式阅读是新楼在前，发表后自己的评论自然位于顶部。
  const orderedComments = useMemo(() => [...comments].reverse(), [comments]);

  // 换集即丢弃乐观置顶；刷新结果包含同文可删评论（刚发表那条会被列为
  // erasable）后由真实记录接管，避免重复显示。
  useEffect(() => {
    if (!ownRecent) return;
    const landed = comments.some((comment) => comment.erasable && bgmCommentPlainText(comment.html) === ownRecent.text);
    if (landed) setOwnRecent(null);
  }, [comments, ownRecent]);
  // 发表成功：滚动到顶部让乐观置顶立即可见。
  useEffect(() => {
    if (ownRecent) listRef.current?.scrollTo?.({ top: 0 });
  }, [ownRecent]);

  const post = useMutation({
    mutationFn: (content: string) => endpoints.bgmPostComment(epId, content, userId),
    onSuccess: (_data, content) => {
      const ownText = content.replace(/^\[quote\][\s\S]*?\[\/quote\]\n?/, "");
      setOwnRecent({
        at: Date.now(),
        replyTo: replyTo?.nickname || "",
        text: ownText.replace(/\s+/g, " ").trim(),
        html: renderOwnCommentHtml(ownText).trim(),
      });
      setComposerText("");
      setReplyTo(null);
      setActionError("");
      setReloadTick((tick) => tick + 1);
    },
    onError: (reason) => setActionError(reason instanceof Error ? reason.message : String(reason)),
  });
  const remove = useMutation({
    mutationFn: (comment: BgmComment) => endpoints.bgmDeleteComment(epId, comment.id, userId),
    onSuccess: () => {
      setPendingDelete(null);
      setActionError("");
      setReloadTick((tick) => tick + 1);
    },
    onError: (reason) => {
      setPendingDelete(null);
      setActionError(reason instanceof Error ? reason.message : String(reason));
    },
  });

  const sectionRef = useRef<HTMLElement>(null);
  const busy = post.isPending || remove.isPending;
  const composerAvailable = bound && epId > 0 && !disabled;
  // 图片容错链：代理地址加载失败（旧后端未部署 /api/v1/bgm/img、代理暂不可
  // 达）→ 自动换直连 https 地址；直连也失败（外站贴图失效）→ 隐藏破图。
  // 媒体 error 事件不冒泡且 React 不在根节点委托它，祖先的 onErrorCapture
  // 收不到：必须挂祖先原生捕获监听，才能覆盖头像与正文全部图片。
  useEffect(() => {
    const rootEl = sectionRef.current;
    if (!rootEl) return;
    const onError = (event: Event) => {
      const img = event.target;
      if (!(img instanceof HTMLImageElement)) return;
      if (img.dataset.fallbackTried) {
        img.style.opacity = "0";
        return;
      }
      const fallback = bgmDirectImageFallback(img.getAttribute("src") || "");
      if (fallback) {
        img.dataset.fallbackTried = "1";
        img.src = fallback;
      } else {
        img.style.opacity = "0";
      }
    };
    rootEl.addEventListener("error", onError, true);
    return () => rootEl.removeEventListener("error", onError, true);
  }, []);
  return (
    <section ref={sectionRef} className="watch-comments glass-surface" aria-label={t("detail.comments.ariaLabel")}>
      <header>
        <strong><MessageSquare size={15} /> {t("detail.comments.title")}</strong>
        <span>{comments.length > 0 ? t("detail.comments.count", { n: comments.length }) : ""}</span>
        <button type="button" className="watch-comments-refresh" aria-label={t("detail.comments.refresh")} disabled={commentsQuery.isFetching} onClick={() => setReloadTick((tick) => tick + 1)}>&#x21bb;</button>
      </header>
      {(!subjectId || subjectId <= 0) && <p className="watch-comments-note">{t("detail.comments.noSubject")}</p>}
      {subjectId && episodesQuery.isLoading && <p className="watch-comments-note">{t("detail.comments.parsingEpisodes")}</p>}
      {/* 分集解析失败此前不渲染任何错误: 查询 502 时评论区空白, 用户只看到
          底部误导性的「暂未匹配到 Bangumi 分集」(生产 bgm.tv 间歇超时实证)。 */}
      {subjectId && episodesQuery.error instanceof Error && <p className="watch-comments-note error">{t("detail.comments.episodeParseFailed", { message: episodesQuery.error.message })}<button type="button" onClick={() => episodesQuery.refetch()}>{t("detail.comments.retry")}</button></p>}
      {subjectId && !episodesQuery.isLoading && episodesQuery.data && epId <= 0 && <p className="watch-comments-note">{t("detail.comments.noEpisode")}</p>}
      {commentsQuery.error instanceof Error && <p className="watch-comments-note error">{commentsQuery.error.message}<button type="button" onClick={() => commentsQuery.refetch()}>{t("detail.comments.retry")}</button></p>}
      {commentsQuery.isSuccess && comments.length === 0 && !ownRecent && <p className="watch-comments-note">{t("detail.comments.empty")}</p>}
      {(orderedComments.length > 0 || ownRecent) && (
        <div className="watch-comments-list" ref={listRef}>
          {ownRecent && (
            <article className="watch-comment own">
              {sessionQuery.data?.avatar
                ? <img className="watch-comment-avatar" src={proxiedBgmImageUrl(sessionQuery.data.avatar)} alt="" loading="lazy" decoding="async" fetchPriority="low" />
                : <span className="watch-comment-avatar placeholder" aria-hidden="true" />}
              <div className="watch-comment-body">
                <div className="watch-comment-meta">
                  <b>{sessionQuery.data?.nickname || t("detail.comments.me")}</b>
                  <small>{t("detail.comments.justNow")}{ownRecent.replyTo ? t("detail.comments.replySuffix", { name: ownRecent.replyTo }) : ""}</small>
                </div>
                <div className="watch-comment-content" dangerouslySetInnerHTML={{ __html: ownRecent.html }} />
              </div>
            </article>
          )}
          {orderedComments.map((comment) => (
            <article key={comment.id} className="watch-comment">
              {comment.avatarUrl
                ? <img className="watch-comment-avatar" src={comment.avatarUrl} alt="" loading="lazy" decoding="async" fetchPriority="low" />
                : <span className="watch-comment-avatar placeholder" aria-hidden="true" />}
              <div className="watch-comment-body">
                <div className="watch-comment-meta">
                  <b>{comment.nickname}</b>
                  <small>{comment.floor != null ? `#${comment.floor}` : ""}{comment.date ? ` · ${comment.date}` : ""}</small>
                  {comment.erasable && !pendingDelete && <button type="button" aria-label={t("detail.comments.deleteComment")} disabled={busy} onClick={() => setPendingDelete(comment)}><Trash2 size={13} /></button>}
                  {!disabled && <button type="button" aria-label={t("detail.comments.replyComment")} disabled={busy} onClick={() => setReplyTo(comment)}><Reply size={13} /></button>}
                </div>
                <div className="watch-comment-content" dangerouslySetInnerHTML={{ __html: comment.html }} />
              </div>
            </article>
          ))}
        </div>
      )}
      {pendingDelete && (
        <div className="watch-comments-confirm" role="alert">
          <span>{t("detail.comments.deleteConfirm")}</span>
          <button type="button" disabled={busy} onClick={() => remove.mutate(pendingDelete)}>{t("detail.comments.delete")}</button>
          <button type="button" onClick={() => setPendingDelete(null)}>{t("detail.comments.cancel")}</button>
        </div>
      )}
      <div className="watch-comments-composer">
        {replyTo && (
          <div className="watch-comments-replying">
            <span>{t("detail.comments.replyingTo", { name: replyTo.nickname })}</span>
            <button type="button" aria-label={t("detail.comments.cancelReply")} onClick={() => setReplyTo(null)}>×</button>
          </div>
        )}
        {actionError && <p className="watch-comments-note error" role="alert">{actionError}</p>}
        {composerAvailable ? (
          <>
            <textarea
              value={composerText}
              rows={2}
              maxLength={4000}
              placeholder={replyTo ? t("detail.comments.replyPlaceholder", { name: replyTo.nickname }) : t("detail.comments.placeholder")}
              aria-label={t("detail.comments.writeAria")}
              onChange={(event) => setComposerText(event.target.value)}
            />
            <div className="watch-comments-actions">
              <small>{t("detail.comments.postHint")}</small>
              <GlassButton className="primary" disabled={busy || !composerText.trim()} onClick={() => post.mutate((replyTo ? buildReplyQuote(replyTo.nickname, replyTo.html) : "") + composerText)}>
                {post.isPending ? t("detail.comments.posting") : <><Send size={13} /> {t("detail.comments.post")}</>}
              </GlassButton>
            </div>
          </>
        ) : (
          <p className="watch-comments-note">
            {disabled
              ? t("detail.comments.guestMode")
              : !bound
                ? t("detail.comments.notBound")
                : episodesQuery.isLoading
                  ? t("detail.comments.parsingBangumi")
                  : episodesQuery.error
                    ? t("detail.comments.parseFailedPost")
                    : t("detail.comments.noMatchPost")}
          </p>
        )}
      </div>
    </section>
  );
}
