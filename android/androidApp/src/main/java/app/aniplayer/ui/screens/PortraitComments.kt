package app.aniplayer.ui.screens

import androidx.compose.runtime.key
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.aniplayer.shared.store.AuthViewState
import android.content.Intent
import android.net.Uri
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateContentSize
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.animate
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.rememberTransformableState
import androidx.compose.foundation.gestures.transformable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.InlineTextContent
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.appendInlineContent
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import app.aniplayer.ui.theme.GlassAlertDialog as AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.Placeholder
import androidx.compose.ui.text.PlaceholderVerticalAlign
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.ui.theme.LightBlue
import coil3.compose.AsyncImage
import coil3.compose.AsyncImagePainter
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import kotlin.math.min

internal data class BgmComment(
    val id: Long = 0,
    val nickname: String = "",
    val avatarUrl: String = "",
    val date: String = "",
    val segments: List<BgmSegment> = emptyList(),
    /** 站点在登录视角下为本会话渲染了删除入口 (即本人吐槽)。 */
    val erasable: Boolean = false,
)

internal enum class BgmTextStyle { BOLD, ITALIC, UNDERLINE, STRIKE, LINK, MENTION }

internal sealed class BgmSegment {
    data class Text(val text: String, val styles: Set<BgmTextStyle> = emptySet(), val linkUrl: String? = null) : BgmSegment()
    data class Emoticon(val code: String, val src: String) : BgmSegment()
    data class Image(val url: String) : BgmSegment()
    data class Quote(val content: String) : BgmSegment()
}

internal sealed class BgmBlock {
    data class Rich(val segments: List<BgmSegment>) : BgmBlock()
    data class Image(val url: String) : BgmBlock()
    data class Quote(val content: String) : BgmBlock()
}

private const val TAG_URL = "BGM_URL"
private val mentionRegex = Regex("@[^\\s@，。！？；：、,.!?…~～]{1,24}")

internal fun absoluteBgmUrl(url: String): String = when {
    url.startsWith("//") -> "https:$url"
    url.startsWith("/") -> "https://bgm.tv$url"
    else -> url
}

private val bgmImageHostRegex = Regex("^https://(bgm\\.tv|lain\\.bgm\\.tv)([/?#].*)?$", RegexOption.IGNORE_CASE)
private const val BGM_IMAGE_PROXY_MARKER = "/api/v1/media/image?"

/**
 * bgm 站内图片(头像/表情/贴图)改走服务端代理: 评论 HTML 由服务端抓取, 客户端
 * 直连 lain.bgm.tv 不保证可达(国内网络常不可达→头像空白)。与 web 端
 * proxiedBgmImageUrl 同语义; 代理走 /api/v1/media/image?purpose=bangumi
 * (服务端自身投影 bgm 头像即用此路径, 容忍 `?r=` 查询串且有磁盘缓存;
 * /api/v1/bgm/img 会拒绝带查询串的头像地址)。外站图片保持直连。
 */
internal fun proxiedBgmImageUrl(value: String): String {
    val absolute = absoluteBgmUrl(value.trim())
    if (bgmImageHostRegex.containsMatchIn(absolute)) {
        return "${BGM_IMAGE_PROXY_MARKER}purpose=bangumi&url=" + java.net.URLEncoder.encode(absolute, "UTF-8")
    }
    return absolute
}

/** 代理图加载失败时的回退地址: 还原直连 https; 非代理路径(外站直连)返回 null。 */
internal fun bgmDirectImageFallback(src: String): String? {
    if (!src.startsWith(BGM_IMAGE_PROXY_MARKER)) return null
    val encoded = src.substringAfter("url=", "").ifBlank { return null }
    val direct = java.net.URLDecoder.decode(encoded, "UTF-8")
    return if (direct.startsWith("https://")) direct else null
}

// ---------------------------------------------------------------------------
// bgm.tv/ep/{id} HTML 解析：官方 v0 API 没有评论端点，吐槽箱只能从页面解析。
// 每条评论结构：<div id="post_N" class="... row_reply ..."> 内含 floor-anchor 日期、
// class="avatar" 背景图、<strong><a> 昵称、<div class="message clearit"> 正文。
// ---------------------------------------------------------------------------

internal fun parseBgmEpComments(pageHtml: String, erasable: Set<Long> = emptySet()): List<BgmComment> {
    val comments = mutableListOf<BgmComment>()
    val starts = Regex("<div id=\"post_\\d+\"").findAll(pageHtml).map { it.range.first }.toList()
    val nickRegex = Regex("<strong><a href=\"[^\"]*\"[^>]*>(.*?)</a></strong>", RegexOption.DOT_MATCHES_ALL)
    val avatarRegex = Regex("class=\"avatar\".*?background-image:url\\('([^']+)'\\)", RegexOption.DOT_MATCHES_ALL)
    val dateRegex = Regex("floor-anchor\">#\\d+</a> - ([^<]+)</small>")
    for ((idx, s) in starts.withIndex()) {
        val end = if (idx + 1 < starts.size) starts[idx + 1] else pageHtml.length
        val block = pageHtml.substring(s, end)
        val message = extractMessageHtml(block) ?: continue
        val segments = parseBgmMessageHtml(message)
        if (segments.isEmpty()) continue
        val id = Regex("id=\"post_(\\d+)\"").find(block)?.groupValues?.get(1)?.toLongOrNull() ?: 0L
        comments.add(
            BgmComment(
                id = id,
                nickname = nickRegex.find(block)?.groupValues?.get(1)?.let(::decodeHtmlEntities)?.trim()?.ifBlank { "匿名" } ?: "匿名",
                avatarUrl = avatarRegex.find(block)?.groupValues?.get(1)?.let(::proxiedBgmImageUrl) ?: "",
                date = dateRegex.find(block)?.groupValues?.get(1)?.trim() ?: "",
                segments = segments,
                erasable = id in erasable,
            ),
        )
    }
    return comments
}

private fun extractMessageHtml(block: String): String? {
    val marker = "message clearit"
    val mi = block.indexOf(marker)
    if (mi < 0) return null
    val from = block.indexOf('>', mi)
    if (from < 0) return null
    var to = block.length
    for (stop in listOf("<div class=\"likes_grid\"", "<div class=\"topic_sub_reply\"", "<div class=\"cmt_sub_content\"")) {
        val p = block.indexOf(stop, from)
        if (p in from until to) to = p
    }
    var content = block.substring(from + 1, to).trim()
    if (content.endsWith("</div>")) content = content.removeSuffix("</div>").trim()
    return content.ifBlank { null }
}

private class HtmlTag(val name: String, val closing: Boolean, val attrs: String)

private fun splitTag(raw: String): HtmlTag {
    var body = raw.trim()
    if (body.endsWith("/")) body = body.dropLast(1).trim()
    val closing = body.startsWith("/")
    if (closing) body = body.drop(1)
    val sp = body.indexOf(' ')
    val name = (if (sp < 0) body else body.substring(0, sp)).lowercase()
    val attrs = if (sp < 0) "" else body.substring(sp + 1)
    return HtmlTag(name, closing, attrs)
}

private fun tagAttr(attrs: String, name: String): String? {
    val m = Regex("$name\\s*=\\s*\"([^\"]*)\"", RegexOption.IGNORE_CASE).find(attrs) ?: return null
    return m.groupValues[1]
}

private fun spanStyleOf(attrs: String): BgmTextStyle? {
    val style = tagAttr(attrs, "style") ?: return null
    return when {
        style.contains("line-through") -> BgmTextStyle.STRIKE
        style.contains("underline") -> BgmTextStyle.UNDERLINE
        Regex("font-style\\s*:\\s*italic").containsMatchIn(style) -> BgmTextStyle.ITALIC
        Regex("font-weight\\s*:\\s*(bold|[6-9]00)").containsMatchIn(style) -> BgmTextStyle.BOLD
        else -> null
    }
}

internal fun decodeHtmlEntities(text: String): String {
    if (!text.contains('&')) return text
    var out = text
    for ((raw, ch) in listOf("&lt;" to "<", "&gt;" to ">", "&quot;" to "\"", "&#39;" to "'", "&apos;" to "'", "&nbsp;" to " ", "&amp;" to "&")) {
        out = out.replace(raw, ch)
    }
    return out
}

/** 打开的行内标签：name 用于闭合匹配，style 为叠加样式，href 仅链接标签携带。 */
private class OpenTag(val name: String, val style: BgmTextStyle? = null, val href: String? = null)

/** 把 bgm.tv 评论正文 HTML 转成分段模型：表情/图片/引用块 + 带样式的文本。 */
internal fun parseBgmMessageHtml(raw: String): List<BgmSegment> {
    val out = mutableListOf<BgmSegment>()
    val openTags = ArrayDeque<OpenTag>()
    val buf = StringBuilder()
    var i = 0

    fun flush() {
        if (buf.isEmpty()) return
        val text = decodeHtmlEntities(buf.toString())
        buf.clear()
        if (text.isEmpty()) return
        val styles = openTags.mapNotNull { it.style }.toSet()
        var linkUrl: String? = null
        for (idx in openTags.indices.reversed()) {
            openTags[idx].href?.let { linkUrl = it; break }
        }
        val base = styles - setOf(BgmTextStyle.LINK, BgmTextStyle.MENTION)
        var cursor = 0
        for (m in mentionRegex.findAll(text)) {
            if (m.range.first > cursor) out.add(BgmSegment.Text(text.substring(cursor, m.range.first), base, linkUrl))
            out.add(BgmSegment.Text(m.value, base + BgmTextStyle.MENTION, linkUrl))
            cursor = m.range.last + 1
        }
        if (cursor < text.length) out.add(BgmSegment.Text(text.substring(cursor), styles, linkUrl))
    }

    while (i < raw.length) {
        val lt = raw.indexOf('<', i)
        if (lt < 0) { buf.append(raw, i, raw.length); break }
        buf.append(raw, i, lt)
        val gt = raw.indexOf('>', lt)
        if (gt < 0) { buf.append(raw, lt, raw.length); break }
        val tag = splitTag(raw.substring(lt + 1, gt))
        i = gt + 1
        when {
            tag.name == "br" -> { flush(); out.add(BgmSegment.Text("\n")) }
            tag.name == "img" && !tag.closing -> {
                flush()
                val src = tagAttr(tag.attrs, "src") ?: continue
                val alt = tagAttr(tag.attrs, "alt") ?: ""
                if (src.contains("/img/smiles/")) {
                    out.add(BgmSegment.Emoticon(alt.ifBlank { "(表情)" }, proxiedBgmImageUrl(src)))
                } else if (src.startsWith("http") || src.startsWith("//")) {
                    out.add(BgmSegment.Image(proxiedBgmImageUrl(src)))
                }
            }
            tag.name == "div" && !tag.closing && (tagAttr(tag.attrs, "class") ?: "").contains("quote") -> {
                flush()
                val close = raw.indexOf("</div>", i)
                if (close > i) {
                    val inner = raw.substring(i, close)
                    val plain = decodeHtmlEntities(inner.replace(Regex("<[^>]*>"), " "))
                        .replace(Regex("\\s{2,}"), " ").trim()
                    if (plain.isNotEmpty()) out.add(BgmSegment.Quote(plain))
                    i = close + "</div>".length
                }
            }
            tag.closing -> {
                val pos = openTags.indexOfLast {
                    it.name == tag.name || (tag.name == "a" && it.name.startsWith("a_")) ||
                        (tag.name == "span" && it.name == "span") ||
                        (tag.name == "strong" && it.name == "b") || (tag.name == "em" && it.name == "i")
                }
                if (pos >= 0) {
                    flush()
                    while (openTags.size > pos) openTags.removeLast()
                }
            }
            tag.name == "span" -> { flush(); openTags.addLast(OpenTag("span", spanStyleOf(tag.attrs))) }
            tag.name == "b" || tag.name == "strong" -> { flush(); openTags.addLast(OpenTag("b", BgmTextStyle.BOLD)) }
            tag.name == "i" || tag.name == "em" -> { flush(); openTags.addLast(OpenTag("i", BgmTextStyle.ITALIC)) }
            tag.name == "u" -> { flush(); openTags.addLast(OpenTag("u", BgmTextStyle.UNDERLINE)) }
            tag.name == "s" || tag.name == "strike" || tag.name == "del" -> { flush(); openTags.addLast(OpenTag("s", BgmTextStyle.STRIKE)) }
            tag.name == "a" -> {
                flush()
                val href = tagAttr(tag.attrs, "href") ?: ""
                when {
                    href.contains("/user/") -> openTags.addLast(OpenTag("a_user", BgmTextStyle.MENTION))
                    href.startsWith("http") || href.startsWith("//") ->
                        openTags.addLast(OpenTag("a_http", BgmTextStyle.LINK, absoluteBgmUrl(href)))
                    else -> openTags.addLast(OpenTag("a_rel"))
                }
            }
            else -> { /* 其余标签透明占位，闭合时按名出栈，不影响样式 */ flush(); openTags.addLast(OpenTag(tag.name)) }
        }
    }
    flush()
    return mergeAdjacent(out)
}

private fun mergeAdjacent(segments: List<BgmSegment>): List<BgmSegment> {
    val out = mutableListOf<BgmSegment>()
    for (seg in segments) {
        val last = out.lastOrNull()
        if (seg is BgmSegment.Text && last is BgmSegment.Text && last.styles == seg.styles && last.linkUrl == seg.linkUrl) {
            out[out.size - 1] = last.copy(text = last.text + seg.text)
        } else {
            out.add(seg)
        }
    }
    return out
}

internal fun blocksOf(segments: List<BgmSegment>): List<BgmBlock> {
    val blocks = mutableListOf<BgmBlock>()
    val rich = mutableListOf<BgmSegment>()
    for (seg in segments) {
        when (seg) {
            is BgmSegment.Image -> {
                if (rich.isNotEmpty()) { blocks.add(BgmBlock.Rich(rich.toList())); rich.clear() }
                blocks.add(BgmBlock.Image(seg.url))
            }
            is BgmSegment.Quote -> {
                if (rich.isNotEmpty()) { blocks.add(BgmBlock.Rich(rich.toList())); rich.clear() }
                blocks.add(BgmBlock.Quote(seg.content))
            }
            else -> rich.add(seg)
        }
    }
    if (rich.isNotEmpty()) blocks.add(BgmBlock.Rich(rich))
    return blocks
}

@Composable
internal fun currentBangumiOwner(client: AniPlayerClient): String? {
    val auth by client.authStore.state.collectAsStateWithLifecycle()
    return (auth as? AuthViewState.SignedIn)?.user?.id?.takeIf { it.isNotBlank() }
}

@Composable
internal fun PortraitComments(
    client: AniPlayerClient,
    bangumiId: Int,
    episode: Double,
    catalogItem: CatalogItem?,
    episodeOriginalName: String? = null,
    episodeName: String? = null,
    displayEpisode: Double = episode,
    episodeKind: String = "tv",
    onCommentCount: (Int) -> Unit = {},
    /** The pager keeps this page composed; only load when the user actually opens it. */
    active: Boolean = true,
) {
    val owner = currentBangumiOwner(client) ?: return
    key(client, owner) {
        AccountComments(
            client, owner, bangumiId, episode, catalogItem, episodeOriginalName, episodeName,
            displayEpisode, episodeKind, onCommentCount, active,
        )
    }
}

@Composable
private fun AccountComments(
    client: AniPlayerClient,
    owner: String,
    bangumiId: Int,
    episode: Double,
    catalogItem: CatalogItem?,
    episodeOriginalName: String?,
    episodeName: String?,
    displayEpisode: Double,
    episodeKind: String,
    onCommentCount: (Int) -> Unit,
    active: Boolean,
) {
    val scope = rememberCoroutineScope()
    val subjectId = catalogItem?.bangumiTv?.subject?.id
    val identity = BgmEpisodeIdentity(bangumiId, subjectId, episode, episodeOriginalName, episodeName, episodeKind)
    var actionContext by remember { mutableStateOf(BgmCommentContext(identity)) }
    // Derive a safe view immediately, before the new episode's load effect runs.
    val currentContext = actionContext.forEpisode(identity)
    var comments by remember { mutableStateOf<List<BgmComment>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var errorMsg by remember { mutableStateOf("") }
    var zoomedImage by remember { mutableStateOf<String?>(null) }
    var reloadTick by remember { mutableStateOf(0) }
    // Tab switches keep the pager page composed; only refetch for a new episode or
    // an explicit reload after posting/deleting.
    var loadedTick by remember(identity) { mutableIntStateOf(-1) }
    var posting by remember { mutableStateOf(false) }
    var postError by remember { mutableStateOf("") }
    var webSession by remember { mutableStateOf(false) }
    val playedReveals = remember(identity) { mutableSetOf<Int>() }
    val identityChanged = actionContext.identity != identity

    LaunchedEffect(identity, reloadTick, active) {
        if (!active || loadedTick == reloadTick) return@LaunchedEffect
        val changed = actionContext.identity != identity
        actionContext = actionContext.forEpisode(identity).let { it.copy(generation = it.generation + 1, epId = 0) }
        val token = actionContext.token
        if (changed) {
            posting = false
            postError = ""
            zoomedImage = null
        }
        loading = true
        errorMsg = ""
        comments = emptyList()
        onCommentCount(0)
        try {
            // The server owns the binding; no local cookie or display number is used as identity.
            webSession = false
            runCatching { client.services.bgmSessionState(owner) }
                .onSuccess { if (actionContext.accepts(token)) webSession = it.bound }
                .onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }
            if (subjectId == null || subjectId <= 0) {
                errorMsg = "该番剧未关联 Bangumi 条目"
                return@LaunchedEffect
            }
            val data = JSONObject(client.services.bgmEpisodeList(subjectId).toString()).optJSONArray("data")
            val target = data?.let { selectBgmEpisodeId(it, episode, episodeOriginalName, episodeName, episodeKind) } ?: 0
            if (target <= 0) {
                if (actionContext.accepts(token)) errorMsg = "未匹配到本集 Bangumi 讨论"
                return@LaunchedEffect
            }
            val payload = client.services.bgmEpisodeComments(target, owner)
            val parsed = withContext(Dispatchers.Default) {
                parseBgmEpComments(payload.html, payload.erasable.toSet())
            }
            if (actionContext.accepts(token)) {
                actionContext = actionContext.resolve(token, target)
                comments = parsed
                onCommentCount(parsed.size)
                loadedTick = reloadTick
            }
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            if (actionContext.accepts(token)) errorMsg = error.message ?: "评论加载失败"
        } finally {
            if (actionContext.accepts(token)) loading = false
        }
    }

    fun send() {
        val target = actionContext.forEpisode(identity)
        if (posting || target.draft.isBlank() || !webSession || target.epId <= 0) return
        // Capture both the provider target and text before suspending; a new episode cannot redirect this action.
        val token = target.token
        val content = target.replyTo?.let(::buildReplyQuote).orEmpty() + target.draft
        posting = true
        postError = ""
        scope.launch {
            try {
                client.services.bgmPostEpisodeComment(target.epId, content, owner)
                if (actionContext.accepts(token)) {
                    actionContext = actionContext.completePost(token)
                    reloadTick++
                }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (actionContext.accepts(token)) postError = error.message ?: "发表失败，请稍后重试"
            } finally {
                if (actionContext.accepts(token)) posting = false
            }
        }
    }

    fun delete() {
        val target = actionContext.forEpisode(identity)
        val comment = target.pendingDelete ?: return
        if (posting || !webSession || target.epId <= 0 || !comment.erasable) return
        val token = target.token
        actionContext = target.copy(pendingDelete = null)
        posting = true
        postError = ""
        scope.launch {
            try {
                client.services.bgmDeleteEpisodeComment(target.epId, comment.id, owner)
                if (actionContext.accepts(token)) reloadTick++
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (actionContext.accepts(token)) postError = error.message ?: "删除失败，请稍后重试"
            } finally {
                if (actionContext.accepts(token)) posting = false
            }
        }
    }

    Column(Modifier.fillMaxSize().imePadding().navigationBarsPadding()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text("${episodeLabel(episodeKind, displayEpisode)} · 剧集讨论", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(1f))
            Text("Bangumi", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.secondary)
        }
        Box(Modifier.fillMaxWidth().weight(1f)) {
            when {
                loading || identityChanged -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator(color = LightBlue, modifier = Modifier.size(32.dp))
                }
                errorMsg.isNotBlank() -> Column(Modifier.align(Alignment.Center).padding(20.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(errorMsg, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    TextButton(onClick = { reloadTick++ }, colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary)) { Text("重新加载") }
                }
                comments.isEmpty() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text("本集还没有评论", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                else -> LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(horizontal = 20.dp),
                ) {
                    itemsIndexed(comments, key = { _, comment -> comment.id }) { index, comment ->
                        CommentReveal(index, playedReveals) {
                            CommentItem(
                                comment,
                                canReply = webSession && currentContext.epId > 0 && !posting,
                                onZoomImage = { zoomedImage = it },
                                onReply = { actionContext = currentContext.copy(replyTo = it) },
                                onDelete = { actionContext = currentContext.copy(pendingDelete = it) },
                            )
                        }
                        if (index < comments.size - 1) {
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.3f), thickness = 0.5.dp)
                        }
                    }
                }
            }
        }
        if (webSession && currentContext.epId > 0 && !identityChanged) {
            CommentComposer(
                text = currentContext.draft,
                onTextChange = { actionContext = currentContext.copy(draft = it) },
                replyTo = currentContext.replyTo,
                onCancelReply = { actionContext = currentContext.copy(replyTo = null) },
                posting = posting,
                error = postError,
                onSend = { send() },
            )
        } else if (!loading && !identityChanged && !webSession && errorMsg.isBlank()) {
            Text("在「我的」绑定 Bangumi 账号后，可发表和回复本集吐槽。", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(horizontal = 20.dp, vertical = 12.dp))
        }
    }
    zoomedImage?.let { url -> BgmImageZoomDialog(imageUrl = url, onDismiss = { zoomedImage = null }) }
    currentContext.pendingDelete?.let {
        AlertDialog(
            onDismissRequest = { actionContext = currentContext.copy(pendingDelete = null) },
            title = { Text("删除吐槽") },
            text = { Text("确认删除这条评论? 删除后不可恢复。") },
            confirmButton = {
                TextButton(onClick = { delete() }, enabled = !posting && currentContext.epId > 0, colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary)) {
                    Text("删除", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = { TextButton(onClick = { actionContext = currentContext.copy(pendingDelete = null) }, colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary)) { Text("取消") } },
        )
    }
}

/** 回复预填：站点同款 [quote] 引用格式，内容截断防超长。 */
internal fun buildReplyQuote(comment: BgmComment): String =
    "[quote]" + comment.nickname + "：" + plainTextOf(comment.segments).take(120) + "[/quote]\n"

internal fun plainTextOf(segments: List<BgmSegment>): String = buildString {
    for (seg in segments) {
        when (seg) {
            is BgmSegment.Text -> append(seg.text)
            is BgmSegment.Emoticon -> append(seg.code)
            is BgmSegment.Image -> append("[图片]")
            is BgmSegment.Quote -> {}
        }
    }
}.replace(Regex("\\s+"), " ").trim()

@Composable
internal fun CommentComposer(
    text: String,
    onTextChange: (String) -> Unit,
    replyTo: BgmComment?,
    onCancelReply: () -> Unit,
    posting: Boolean,
    error: String,
    onSend: () -> Unit,
) {
    val focusRequester = remember { FocusRequester() }
    val keyboard = LocalSoftwareKeyboardController.current
    LaunchedEffect(replyTo?.id) {
        if (replyTo != null) {
            focusRequester.requestFocus()
            keyboard?.show()
        }
    }
    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp)) {
        if (replyTo != null) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("回复 " + replyTo.nickname, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.secondary, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                TextButton(onClick = onCancelReply, colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary), modifier = Modifier.heightIn(min = 48.dp)) { Text("取消回复") }
            }
        }
        Surface(
            shape = RoundedCornerShape(18.dp),
            color = MaterialTheme.colorScheme.surface,
            border = androidx.compose.foundation.BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        ) {
            Row(
                Modifier.fillMaxWidth().padding(start = 12.dp, end = 6.dp, top = 6.dp, bottom = 6.dp),
                verticalAlignment = Alignment.Bottom,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                BasicTextField(
                    value = text,
                    onValueChange = onTextChange,
                    textStyle = MaterialTheme.typography.bodyMedium.copy(color = MaterialTheme.colorScheme.onSurface),
                    cursorBrush = androidx.compose.ui.graphics.SolidColor(MaterialTheme.colorScheme.secondary),
                    modifier = Modifier.weight(1f).heightIn(min = 48.dp).focusRequester(focusRequester),
                    minLines = 1,
                    maxLines = 5,
                    decorationBox = { inner ->
                        Box(Modifier.padding(vertical = 12.dp), contentAlignment = Alignment.CenterStart) {
                            if (text.isEmpty()) Text(if (replyTo != null) "回复 " + replyTo.nickname + "…" else "发表本集吐槽…", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            inner()
                        }
                    },
                )
                androidx.compose.material3.FilledIconButton(
                    onClick = onSend,
                    enabled = !posting && text.isNotBlank(),
                    modifier = Modifier.size(48.dp),
                    colors = androidx.compose.material3.IconButtonDefaults.filledIconButtonColors(containerColor = MaterialTheme.colorScheme.primary, contentColor = MaterialTheme.colorScheme.onPrimary),
                ) {
                    if (posting) CircularProgressIndicator(color = MaterialTheme.colorScheme.onPrimary, modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                    else Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "发表本集吐槽")
                }
            }
        }
        if (error.isNotBlank()) Text(error, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(top = 4.dp))
    }
}

/** 首次进入视口时淡入上移，滚动回收后不重播。 */
@Composable
private fun CommentReveal(index: Int, played: MutableSet<Int>, content: @Composable () -> Unit) {
    val already = index in played
    val alpha = remember { Animatable(if (already) 1f else 0f) }
    val shiftY = remember { Animatable(if (already) 0f else 22f) }
    LaunchedEffect(Unit) {
        if (already) return@LaunchedEffect
        played.add(index)
        delay(min(index, 8) * 35L)
        launch { alpha.animateTo(1f, tween(240)) }
        shiftY.animateTo(0f, tween(300, easing = FastOutSlowInEasing))
    }
    Box(Modifier.graphicsLayer {
        this.alpha = alpha.value
        this.translationY = shiftY.value
    }) { content() }
}

@Composable
internal fun CommentItem(
    comment: BgmComment,
    onZoomImage: (String) -> Unit,
    onReply: (BgmComment) -> Unit,
    onDelete: (BgmComment) -> Unit,
    canReply: Boolean = true,
) {
    Column(Modifier.fillMaxWidth().padding(top = 10.dp, bottom = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            CommentAvatar(comment.avatarUrl, comment.nickname)
            Column(Modifier.weight(1f)) {
                Text(comment.nickname, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold, color = MaterialTheme.colorScheme.secondary)
                if (comment.date.isNotBlank()) Text(comment.date, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Row {
                TextButton(onClick = { onReply(comment) }, colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary), enabled = canReply, contentPadding = PaddingValues(horizontal = 7.dp), modifier = Modifier.widthIn(min = 48.dp).heightIn(min = 48.dp)) {
                    Text("回复", style = MaterialTheme.typography.labelMedium)
                }
                if (comment.erasable) {
                    TextButton(onClick = { onDelete(comment) }, colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary), enabled = canReply, contentPadding = PaddingValues(horizontal = 7.dp), modifier = Modifier.widthIn(min = 48.dp).heightIn(min = 48.dp)) {
                        Text("删除", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.error)
                    }
                }
            }
        }
        val blocks = remember(comment.segments) { blocksOf(comment.segments) }
        Column(Modifier.padding(start = 38.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            blocks.forEach { block ->
                when (block) {
                    is BgmBlock.Rich -> BgmRichText(block.segments)
                    is BgmBlock.Image -> CommentImage(block.url, onZoomImage)
                    is BgmBlock.Quote -> QuoteBlock(block.content)
                }
            }
        }
    }
}

/** 头像加载容错链: 服务端代理 → 直连绝对地址 → 字母占位(与 web 端一致)。 */
@Composable
private fun CommentAvatar(avatarUrl: String, nickname: String) {
    var direct by remember(avatarUrl) { mutableStateOf<String?>(null) }
    var failed by remember(avatarUrl) { mutableStateOf(false) }
    val model = when {
        avatarUrl.isBlank() || failed -> null
        direct != null -> direct
        else -> resolveCoverUrl(avatarUrl)
    }
    if (model != null) {
        AsyncImage(
            model = model,
            contentDescription = null,
            contentScale = ContentScale.Crop,
            onState = { state ->
                if (state is AsyncImagePainter.State.Error) {
                    if (direct == null) direct = bgmDirectImageFallback(avatarUrl) ?: run { failed = true; null }
                    else failed = true
                }
            },
            modifier = Modifier.size(30.dp).clip(CircleShape),
        )
    } else {
        Box(Modifier.size(30.dp).clip(CircleShape).background(LightBlue.copy(alpha = 0.15f)), contentAlignment = Alignment.Center) {
            Text(nickname.take(1), style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.secondary)
        }
    }
}

@Composable
private fun BgmRichText(segments: List<BgmSegment>, modifier: Modifier = Modifier) {
    val actionColor = MaterialTheme.colorScheme.secondary
    val (annotated, inlineContent) = remember(segments, actionColor) { buildBgmAnnotated(segments, actionColor) }
    val layout = remember { mutableStateOf<TextLayoutResult?>(null) }
    val context = LocalContext.current
    Text(
        text = annotated,
        style = MaterialTheme.typography.bodyMedium.copy(lineHeight = MaterialTheme.typography.bodyMedium.fontSize * 1.6f),
        color = MaterialTheme.colorScheme.onSurface,
        inlineContent = inlineContent,
        onTextLayout = { layout.value = it },
        modifier = modifier.pointerInput(segments) {
            detectTapGestures { pos ->
                layout.value?.let { l ->
                    val off = l.getOffsetForPosition(pos)
                    annotated.getStringAnnotations(TAG_URL, off, off).firstOrNull()?.let { ann ->
                        runCatching {
                            // 只放行网页链接: 远端评论内容若携带 intent:// 等 schemes,
                            // 显式定向到其他应用的导出组件 (VULN-032)。
                            val target = Uri.parse(ann.item)
                            if (target.scheme == "http" || target.scheme == "https") {
                                context.startActivity(
                                    Intent(Intent.ACTION_VIEW, target).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                                )
                            }
                        }
                    }
                }
            }
        },
    )
}

private fun buildBgmAnnotated(segments: List<BgmSegment>, actionColor: Color): Pair<AnnotatedString, Map<String, InlineTextContent>> {
    val inline = mutableMapOf<String, InlineTextContent>()
    var emoSeq = 0
    val text = buildAnnotatedString {
        for (seg in segments) {
            when (seg) {
                is BgmSegment.Text -> {
                    if (seg.linkUrl != null) pushStringAnnotation(TAG_URL, seg.linkUrl)
                    val styles = mutableListOf<SpanStyle>()
                    if (BgmTextStyle.BOLD in seg.styles) styles.add(SpanStyle(fontWeight = FontWeight.Bold))
                    if (BgmTextStyle.ITALIC in seg.styles) styles.add(SpanStyle(fontStyle = FontStyle.Italic))
                    if (BgmTextStyle.UNDERLINE in seg.styles) styles.add(SpanStyle(textDecoration = TextDecoration.Underline))
                    if (BgmTextStyle.STRIKE in seg.styles) styles.add(SpanStyle(textDecoration = TextDecoration.LineThrough))
                    if (BgmTextStyle.LINK in seg.styles) styles.add(SpanStyle(color = actionColor, textDecoration = TextDecoration.Underline))
                    if (BgmTextStyle.MENTION in seg.styles) {
                        styles.add(SpanStyle(color = actionColor, fontWeight = FontWeight.SemiBold, background = LightBlue.copy(alpha = 0.12f)))
                    }
                    styles.forEach { pushStyle(it) }
                    append(seg.text)
                    repeat(styles.size) { pop() }
                    if (seg.linkUrl != null) pop()
                }
                is BgmSegment.Emoticon -> {
                    val key = "emo-" + (emoSeq++) + "-" + seg.code
                    inline[key] = InlineTextContent(
                        Placeholder(22.sp, 22.sp, PlaceholderVerticalAlign.TextCenter),
                    ) { BgmEmoticon(seg.code, seg.src) }
                    appendInlineContent(key, seg.code)
                }
                else -> {}
            }
        }
    }
    return text to inline
}

@Composable
private fun BgmEmoticon(code: String, src: String) {
    var failed by remember(src) { mutableStateOf(false) }
    if (failed || src.isBlank()) {
        Text(
            code,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1,
        )
    } else {
        AsyncImage(
            model = resolveCoverUrl(src),
            contentDescription = code,
            onState = { state -> if (state is AsyncImagePainter.State.Error) failed = true },
            modifier = Modifier.size(22.dp),
        )
    }
}

@Composable
private fun CommentImage(url: String, onZoom: (String) -> Unit) {
    val resolved = remember(url) { resolveCoverUrl(url) ?: url }
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.4f),
        modifier = Modifier.animateContentSize(),
    ) {
        AsyncImage(
            model = resolved,
            contentDescription = "评论图片",
            contentScale = ContentScale.FillWidth,
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(max = 320.dp)
                .clickable { onZoom(resolved) },
        )
    }
}

@Composable
private fun QuoteBlock(content: String) {
    Row(
        Modifier
            .fillMaxWidth()
            .height(IntrinsicSize.Min)
            .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f), RoundedCornerShape(8.dp)),
    ) {
        Box(
            Modifier
                .width(3.dp)
                .fillMaxHeight()
                .background(LightBlue.copy(alpha = 0.55f)),
        )
        Text(
            content,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(horizontal = 9.dp, vertical = 6.dp),
        )
    }
}

@Composable
private fun BgmImageZoomDialog(imageUrl: String, onDismiss: () -> Unit) {
    var visible by remember { mutableStateOf(false) }
    var scale by remember { mutableFloatStateOf(1f) }
    var offset by remember { mutableStateOf(Offset.Zero) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(Unit) { visible = true }
    val backdrop by animateFloatAsState(if (visible) 1f else 0f, tween(200), label = "backdrop")

    fun close() {
        scope.launch {
            visible = false
            delay(230)
            onDismiss()
        }
    }
    val transformState = rememberTransformableState { zoom, pan, _ ->
        val next = (scale * zoom).coerceIn(1f, 5f)
        scale = next
        offset = if (next <= 1.01f) Offset.Zero else offset + pan
    }

    Dialog(
        onDismissRequest = { close() },
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
    ) {
        Box(
            Modifier
                .fillMaxSize()
                .background(Color.Black.copy(alpha = 0.92f * backdrop))
                .pointerInput(Unit) {
                    detectTapGestures(
                        onTap = {
                            if (scale <= 1.02f) {
                                close()
                            } else {
                                scope.launch {
                                    animate(scale, 1f, animationSpec = tween(220)) { v, _ -> scale = v }
                                    offset = Offset.Zero
                                }
                            }
                        },
                        onDoubleTap = {
                            scope.launch {
                                val target = if (scale > 1.5f) 1f else 2.5f
                                animate(scale, target, animationSpec = tween(220)) { v, _ -> scale = v }
                                if (target == 1f) offset = Offset.Zero
                            }
                        },
                    )
                },
            contentAlignment = Alignment.Center,
        ) {
            AnimatedVisibility(
                visible = visible,
                enter = scaleIn(
                    initialScale = 0.85f,
                    animationSpec = spring(dampingRatio = 0.85f, stiffness = 380f),
                ) + fadeIn(tween(180)),
                exit = scaleOut(targetScale = 0.88f, animationSpec = tween(210)) + fadeOut(tween(210)),
            ) {
                AsyncImage(
                    model = imageUrl,
                    contentDescription = "评论图片",
                    contentScale = ContentScale.Fit,
                    modifier = Modifier
                        .fillMaxSize()
                        .graphicsLayer {
                            scaleX = scale
                            scaleY = scale
                            translationX = offset.x
                            translationY = offset.y
                        }
                        .pointerInput(Unit) {
                            detectTapGestures(
                                onTap = { if (scale <= 1.02f) close() },
                            )
                        }
                        .transformable(transformState),
                )
            }
        }
    }
}
