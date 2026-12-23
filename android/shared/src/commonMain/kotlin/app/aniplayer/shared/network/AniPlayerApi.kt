package app.aniplayer.shared.network

import app.aniplayer.shared.model.*
import io.ktor.client.HttpClient
import io.ktor.client.plugins.HttpTimeoutConfig
import io.ktor.client.plugins.timeout
import io.ktor.client.plugins.websocket.ClientWebSocketSession
import io.ktor.client.plugins.websocket.webSocketSession
import io.ktor.client.request.HttpRequestBuilder
import io.ktor.client.request.delete
import io.ktor.client.request.get
import io.ktor.client.request.header
import io.ktor.client.request.parameter
import io.ktor.client.request.patch
import io.ktor.client.request.post
import io.ktor.client.request.prepareGet
import io.ktor.client.request.put
import io.ktor.client.request.setBody
import io.ktor.client.statement.HttpResponse
import io.ktor.client.statement.bodyAsBytes
import io.ktor.client.statement.bodyAsChannel
import io.ktor.client.statement.bodyAsText
import io.ktor.http.ContentType
import io.ktor.http.HttpStatusCode
import io.ktor.http.Url
import io.ktor.http.contentType
import io.ktor.utils.io.readRemaining
import kotlinx.io.readByteArray
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlin.math.floor

class AniPlayerApi(
    baseUrl: String,
    secureCookieStore: SecureCookieStore,
    private val onUnauthorized: suspend () -> Unit = {},
    allowInsecureHttp: Boolean = false,
    httpClientFactory: ((SessionCookieStorage, Json) -> HttpClient)? = null,
    private val clock: EpochClock = SystemEpochClock,
) : AutoCloseable {
    val baseUrl: Url = validateBaseUrl(baseUrl, allowInsecureHttp)
    private val insecureHttpAllowed = allowInsecureHttp
    private val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        coerceInputValues = true
    }
    private val cookies = SessionCookieStorage(this.baseUrl.host, secureCookieStore, clock)
    private val client = httpClientFactory?.invoke(cookies, json) ?: createPlatformHttpClient(cookies, json)
    private val unauthorizedMutex = Mutex()
    private var notifyingUnauthorized = false

    suspend fun initialize() = cookies.initialize()

    suspend fun login(username: String, password: String): AuthState {
        clearPlaybackCaches()
        request<AuthState> { client.post(url("api/auth/login")) {
            contentType(ContentType.Application.Json)
            setBody(AuthCredentials(username, password))
        } }
        return authState()
    }

    suspend fun logout(): AuthState = try {
        request<AuthState> { client.post(url("api/auth/logout")) }
    } finally {
        clearSession()
    }

    suspend fun authState(): AuthState = request { client.get(url("api/v1/auth/state")) }

    suspend fun catalog(refresh: Boolean = false): CatalogPayload = request {
        client.get(url("api/v1/catalog")) { if (refresh) parameter("refresh", "true") }
    }

    suspend fun episodeExtras(bangumiId: Int): EpisodeExtras = request {
        client.get(url("api/v1/library/$bangumiId/extras"))
    }

    fun extraUrl(bangumiId: Int, id: String): String {
        require(id.matches(Regex("[0-9a-f]{64}")))
        return url("api/v1/library/$bangumiId/extras/$id")
    }

    suspend fun episodes(bangumiId: Int): EpisodeCatalog = request {
        client.get(url("api/v1/library/$bangumiId/episodes"))
    }

    // ---- bgm.tv 代理: 国内直连不可达时由服务器代取/代发, 评论区服务端缓存 5h ----
    // bgm 会话按 AniPlayer 账号存储在服务端, 所有设备登录同账号即共享绑定。

    /** 章节列表(原始 bgm v0 JSON), 供吐槽箱集 id 匹配。 */
    suspend fun bgmEpisodeList(subjectId: Int): JsonElement = request {
        client.get(url("api/v1/bgm/episodes")) { parameter("subject_id", subjectId) }
    }

    private fun HttpRequestBuilder.bgmOwner(expectedUserId: String?) {
        if (expectedUserId != null) {
            require(expectedUserId.isNotBlank())
            header("X-Expected-User-Id", expectedUserId)
        }
    }

    /** 账号绑定的 bgm 会话状态。 */
    suspend fun bgmSessionState(expectedUserId: String? = null): BgmSessionState = request {
        client.get(url("api/v1/bgm/session")) { bgmOwner(expectedUserId) }
    }

    /** 上传本机 WebView 采集的 bgm 登录会话, 绑定到当前账号。 */
    suspend fun bgmUploadSession(cookie: String, ua: String, expectedUserId: String? = null): BgmSessionState = request {
        client.post(url("api/v1/bgm/session")) {
            bgmOwner(expectedUserId)
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject {
                put("cookie", cookie)
                put("ua", ua)
            })
        }
    }

    /** 解绑: 清除账号下的 bgm 会话(所有设备同步解除)。 */
    suspend fun bgmUnbindSession(expectedUserId: String? = null): BgmSessionState = request {
        client.delete(url("api/v1/bgm/session")) { bgmOwner(expectedUserId) }
    }

    /** 当前账号绑定的邮箱(未绑定为空串)。 */
    suspend fun accountEmail(): app.aniplayer.shared.model.AccountEmail = request {
        client.get(url("api/v1/account/email"))
    }

    /** 请求邮箱绑定验证码(服务端邮箱发送, 同账号 60 秒冷却)。 */
    suspend fun sendAccountEmailCode(email: String): app.aniplayer.shared.model.EmailCodeResponse = request {
        client.post(url("api/v1/account/email/code")) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("email", email) })
        }
    }

    /** 提交验证码完成绑定。 */
    suspend fun verifyAccountEmail(email: String, code: String): app.aniplayer.shared.model.AccountEmail = request {
        client.post(url("api/v1/account/email/verify")) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("email", email); put("code", code) })
        }
    }

    /** 解绑邮箱。 */
    suspend fun unbindAccountEmail(): app.aniplayer.shared.model.OkResponse = request {
        client.delete(url("api/v1/account/email"))
    }

    /** 追番更新邮件提醒开关(需已绑定邮箱)。 */
    suspend fun setAccountEmailPush(enabled: Boolean): app.aniplayer.shared.model.AccountEmail = request {
        client.post(url("api/v1/account/email/push")) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("enabled", enabled) })
        }
    }

    /** 邮箱验证码登录: 请求发送登录验证码(仅已绑定邮箱的账户)。 */
    suspend fun sendLoginEmailCode(email: String): app.aniplayer.shared.model.EmailCodeResponse = request {
        client.post(url("api/v1/auth/email/code")) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("email", email) })
        }
    }

    /** 邮箱验证码登录: 成功后会话 cookie 由 cookieJar 接管。 */
    suspend fun loginWithEmailCode(email: String, code: String): app.aniplayer.shared.model.AuthState = request {
        client.post(url("api/v1/auth/email/login")) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("email", email); put("code", code) })
        }
    }

    /** 章节吐槽箱页面 HTML + 当前账号可删除集合(服务端缓存 5 小时)。 */
    suspend fun bgmEpisodeComments(epId: Int, expectedUserId: String? = null): BgmCommentsPayload = request {
        client.get(url("api/v1/bgm/ep/$epId/comments")) { bgmOwner(expectedUserId) }
    }

    /** 委托服务器发表章节吐槽(bgm 会话由服务端按账号提供)。 */
    suspend fun bgmPostEpisodeComment(epId: Int, content: String, expectedUserId: String? = null) {
        request<JsonObject> {
            client.post(url("api/v1/bgm/ep/$epId/comments")) {
                bgmOwner(expectedUserId)
                contentType(ContentType.Application.Json)
                setBody(buildJsonObject { put("content", content) })
            }
        }
    }

    /** 委托服务器删除自己的章节吐槽。 */
    suspend fun bgmDeleteEpisodeComment(epId: Int, commentId: Long, expectedUserId: String? = null) {
        request<JsonObject> {
            client.post(url("api/v1/bgm/ep/$epId/comments/$commentId/delete")) {
                bgmOwner(expectedUserId)
                contentType(ContentType.Application.Json)
                setBody(buildJsonObject { put("confirm", true) })
            }
        }
    }

    /** 以用户 bgm 账号对番剧评分(1-10)并可附短评(服务端 cookie 代理发表, 未收藏时按 interest 建收藏)。 */
    suspend fun bgmRateSubject(subjectId: Int, rating: Int, comment: String, interest: String, expectedUserId: String? = null) {
        request<JsonObject> {
            client.post(url("api/v1/bgm/subject/$subjectId/rate")) {
                bgmOwner(expectedUserId)
                contentType(ContentType.Application.Json)
                setBody(buildJsonObject {
                    put("rating", rating)
                    put("comment", comment)
                    put("interest", interest)
                })
            }
        }
    }

    // Per-episode single-flight: keep UI/coordinator deduplication without blocking a new episode.
    private val metadataCache = PlaybackRequestCache<VideoMeta>(60_000, clock::nowMillis)

    private fun mediaCacheKey(bangumiId: Int, episode: Double, file: Int, episodeKind: String) =
        "$bangumiId:${episodeQuery(episode)}:$file:$episodeKind"

    private fun mediaQuery(bangumiId: Int, episode: Double, file: Int, episodeKind: String) =
        "?bangumi_id=$bangumiId&episode=${episodeQuery(episode)}&file=$file" + if (episodeKind == "sp") "&kind=sp" else ""

    suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String = "tv"): VideoMeta =
        metadataCache.get(mediaCacheKey(bangumiId, episode, file, episodeKind)) {
            videoMetaRequest(bangumiId, episode, file, episodeKind)
        }

    suspend fun selectedVideoMeta(bangumiId: Int, episode: Double, file: Int, sourceVersion: String, episodeKind: String = "tv"): VideoMeta =
        videoMetaRequest(bangumiId, episode, file, episodeKind, sourceVersion)

    private suspend fun videoMetaRequest(bangumiId: Int, episode: Double, file: Int, episodeKind: String, sourceVersion: String? = null): VideoMeta = request {
        client.get(url("api/video/meta")) {
            parameter("bangumi_id", bangumiId)
            parameter("episode", episodeQuery(episode))
            parameter("file", file)
            if (episodeKind == "sp") parameter("kind", episodeKind)
            sourceVersion?.let { parameter("source_version", it) }
        }
    }

    fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String = "tv"): String =
        url("api/video") + mediaQuery(bangumiId, episode, file, episodeKind)

    suspend fun watchProgress(): WatchProgressPayload = request {
        client.get(url("api/v1/watch-progress"))
    }

    suspend fun saveWatchProgress(update: WatchProgressUpdate): WatchProgressSaved = request {
        client.put(url("api/v1/watch-progress")) {
            contentType(ContentType.Application.Json)
            setBody(update)
        }
    }

    suspend fun startTranscode(start: TranscodeStart): TranscodeStatus = request {
        client.post(url("api/transcode/start")) {
            contentType(ContentType.Application.Json)
            setBody(start)
        }
    }

    // ---- 偏好 / 追番 ----

    suspend fun preferences(): PreferencesPayload = request { client.get(url("api/v1/preferences")) }

    suspend fun patchPreferences(patch: PreferencesPatch): PreferencesPayload = request {
        client.patch(url("api/v1/preferences")) {
            contentType(ContentType.Application.Json)
            setBody(patch)
        }
    }

    suspend fun follow(bangumiId: Int, follow: Boolean): FollowResponse = request {
        client.post(url("api/user-follow")) {
            contentType(ContentType.Application.Json)
            setBody(FollowRequest(bangumiId, follow))
        }
    }

    suspend fun episodeDownloadStatus(bangumiId: Int, episode: Double): EpisodeDownloadStatus = request {
        client.get(url("api/v1/library/$bangumiId/episodes/${episodeQuery(episode)}/download"))
    }

    suspend fun rescrape(libraryKey: String): OkResponse = request {
        client.post(url("api/v1/library/${encodePath(libraryKey)}/rescrape"))
    }

    // ---- 后台任务 ----

    suspend fun jobs(): JobsPayload = request { client.get(url("api/v1/jobs")) }

    suspend fun pikPakRescueTasks(): PikPakRescuePayload =
        request { client.get(url("api/v1/pikpak/rescue-tasks")) }

    suspend fun jobAction(jobId: String, action: String): OkResponse = request {
        client.post(url("api/v1/jobs/action")) {
            contentType(ContentType.Application.Json)
            setBody(JobActionRequest(jobId, action))
        }
    }

    /** 系列归并确认: 两目录是否同一系列。 */
    suspend fun resolveSeriesReview(pairKey: String, sameSeries: Boolean): OkResponse = request {
        client.post(url("api/v1/series-reviews/" + encodePath(pairKey) + "/resolve")) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("same_series", sameSeries) })
        }
    }

    // ---- 追番新集提醒 ----

    suspend fun notifications(): NotificationsPayload = request { client.get(url("api/v1/notifications")) }

    suspend fun notificationsMarkRead(ids: List<String> = emptyList(), markAll: Boolean = false): NotificationsPayload = request {
        client.post(url("api/v1/notifications/read")) {
            contentType(ContentType.Application.Json)
            setBody(NotificationsReadRequest(ids, markAll))
        }
    }

    suspend fun pushStatus(): PushStatusPayload = request { client.get(url("api/v1/push/status")) }

    suspend fun uiFonts(): UiFontsPayload = request { client.get(url("api/v1/ui/fonts")) }

    /** 上传界面字体（管理员; TTF/OTF/TTC/WOFF/WOFF2, 40MB 内）。 */
    suspend fun uploadUiFont(bytes: ByteArray, filename: String): UiFontsPayload = request {
        require(Regex("[A-Za-z0-9_-]{1,48}\\.(ttf|otf|ttc|woff2?)", RegexOption.IGNORE_CASE).matches(filename))
        require(bytes.size in 1..40 * 1024 * 1024)
        client.post(url("api/v1/ui/fonts")) {
            parameter("filename", filename)
            contentType(ContentType.Application.OctetStream)
            setBody(bytes)
        }
    }

    /** 删除界面字体（管理员）。 */
    suspend fun deleteUiFont(fontId: String): UiFontsPayload = request {
        require(Regex("[A-Za-z0-9_-]{1,48}").matches(fontId))
        client.delete(url("api/v1/ui/fonts/$fontId"))
    }

    // ---- Mikan 发现与订阅 ----

    suspend fun mikanCalendar(day: String): MikanListPayload = request {
        client.get(url("api/mikan/calendar")) { parameter("day", day) }
    }

    suspend fun mikanSearch(query: String): MikanListPayload = request {
        client.get(url("api/mikan/search")) { parameter("q", query) }
    }

    // 后端 /api/mikan/bangumi/{id} 直接返回扁平详情对象（与网页端 payload||item||detail 兜底一致）。
    // 带 subgroup_id 时服务端额外返回该字幕组的 rss_preview（最近 10 条）。
    suspend fun mikanDetail(id: Int, subgroupId: Int? = null): MikanDetail = request {
        client.get(url("api/mikan/bangumi/$id")) {
            subgroupId?.let { parameter("subgroup_id", it) }
        }
    }

    suspend fun subscribe(request: SubscribeRequest): OkResponse = request {
        client.post(url("api/v1/subscriptions")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    // ---- 弹幕 ----

    suspend fun danmaku(bangumiId: Int, episode: Double, file: Int, episodeKind: String = "tv"): DanmakuPayload = request {
        client.get(url("api/v1/danmaku")) {
            parameter("bangumi_id", bangumiId)
            parameter("episode", episodeQuery(episode))
            parameter("file", file)
            if (episodeKind == "sp") parameter("kind", episodeKind)
        }
    }

    suspend fun danmakuFonts(): DanmakuFontsPayload = request { client.get(url("api/v1/danmaku/fonts")) }

    suspend fun acousticEpisode(
        bangumiId: Int,
        episode: Double,
        file: Int = 0,
        episodeKind: String = "tv",
    ): AcousticEpisodePayload = request {
        client.get(url("api/v1/acoustic/episode")) {
            parameter("bangumi_id", bangumiId)
            parameter("episode", episodeQuery(episode))
            parameter("file", file)
            parameter("episode_kind", episodeKind)
        }
    }

    suspend fun recognizeAcousticEpisode(request: AcousticRecognizeRequest): AcousticEpisodePayload = request {
        client.post(url("api/v1/acoustic/recognize")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun chooseDanmaku(request: DanmakuMatchRequest): DanmakuPayload = request {
        client.post(url("api/v1/danmaku/match")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun refreshDanmaku(request: DanmakuRefreshRequest): DanmakuPayload = request {
        client.post(url("api/v1/danmaku/refresh")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    // ---- 弹弹play 个人账号发送（cookie 会话；token 存服务端 per-user，不落客户端） ----

    suspend fun danmuPlayStatus(): DanmuPlayStatus = request {
        client.get(url("api/v1/danmaku/danmu/status"))
    }

    suspend fun bindDanmuAccount(token: String): DanmuAccountResult = request {
        client.put(url("api/v1/danmaku/danmu/account")) {
            contentType(ContentType.Application.Json)
            setBody(DanmuAccountRequest(token))
        }
    }

    suspend fun unbindDanmuAccount(): DanmuAccountResult = request {
        client.delete(url("api/v1/danmaku/danmu/account"))
    }

    suspend fun danmuPlayMatch(media: PlaybackMediaKey): DanmuPlayMatchResult = requestDanmuMatch(media)

    suspend fun danmuPlayMatch(title: String, episode: Int): DanmuPlayMatchResult =
        requestDanmuMatch(DanmuPlayMatchRequest(title, episode))

    private suspend inline fun <reified T : Any> requestDanmuMatch(target: T): DanmuPlayMatchResult = request {
        client.post(url("api/v1/danmaku/danmu/match")) {
            contentType(ContentType.Application.Json)
            setBody(target)
        }
    }

    suspend fun danmuPlaySend(
        episodeId: Long,
        text: String,
        mode: Int,
        color: Int,
        position: Double,
    ): DanmuPlaySendResult = request {
        client.post(url("api/v1/danmaku/danmu/send")) {
            contentType(ContentType.Application.Json)
            setBody(DanmuPlaySendRequest(episodeId, text, mode, color, position))
        }
    }

    // ---- 字幕 ----

    private val subtitleCatalogCache = PlaybackRequestCache<SubtitlesPayload>(30_000, clock::nowMillis)

    suspend fun subtitles(
        bangumiId: Int, episode: Double, file: Int, episodeKind: String = "tv", refresh: Boolean = false,
    ): SubtitlesPayload {
        val key = mediaCacheKey(bangumiId, episode, file, episodeKind)
        if (refresh) subtitleCatalogCache.invalidate(key)
        return subtitleCatalogCache.get(key) { subtitlesRequest(bangumiId, episode, file, episodeKind) }
    }

    suspend fun selectedSubtitles(bangumiId: Int, episode: Double, file: Int, sourceVersion: String, episodeKind: String = "tv"): SubtitlesPayload =
        subtitlesRequest(bangumiId, episode, file, episodeKind, sourceVersion)

    private suspend fun subtitlesRequest(
        bangumiId: Int, episode: Double, file: Int, episodeKind: String, sourceVersion: String? = null,
    ): SubtitlesPayload = request {
        client.get(url("api/subtitles")) {
            parameter("bangumi_id", bangumiId)
            parameter("episode", episodeQuery(episode))
            parameter("file", file)
            if (episodeKind == "sp") parameter("kind", episodeKind)
            sourceVersion?.let { parameter("source_version", it) }
        }
    }

    suspend fun searchOpenSubtitles(request: OpenSubtitlesRequest): OkResponse = request<OkResponse> {
        client.post(url("api/subtitles/opensubtitles")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }.also {
        subtitleCatalogCache.invalidate(mediaCacheKey(request.bangumiId, request.episode, request.file, request.episodeKind))
    }

    /** 下载弹幕字体文件（cookie 会话复用；由调用方缓存到本地文件）。 */
    suspend fun danmakuFontBytes(url: String): ByteArray =
        client.get(absoluteUrl(url)).bodyAsBytes()

    /**
     * 预热默认软字幕：按 subtitleVttUrl 构造的地址拉取完整 VTT（cookie 会话）。
     * 冷提取在服务端按 文件身份+轨道+编解码 缓存，渲染参数命中后重渲染；
     * 字节由调用方丢弃——只为把整轨提取提前到详情页浏览阶段。
     */
    suspend fun subtitleVttBytes(url: String): ByteArray =
        client.get(absoluteUrl(url)).bodyAsBytes()

    /** 外挂 VTT 轨道地址：偏移/位置/字号由服务端渲染进 VTT。 */
    fun subtitleVttUrl(
        bangumiId: Int,
        episode: Double,
        file: Int,
        subtitleId: String,
        offset: Double,
        sourceStartTime: Double,
        line: Int,
        size: Int,
        episodeKind: String = "tv",
    ): String = url("api/subtitles/vtt") +
        mediaQuery(bangumiId, episode, file, episodeKind) +
        "&subtitle=${encodePath(subtitleId)}" +
        "&offset=$offset&source_start=${sourceStartTime.format3()}&line=$line&size=$size"

    private fun Double.format3(): String {
        // 「整除+取模」拼装对负数失效（-1.5 → "-1.-500"）：按符号拆绝对值处理，
        // 并四舍五入避免截断偏差。当前调用方 source_start 恒 >= 0，此为防御性修复。
        val scaled = kotlin.math.round(this * 1000).toLong()
        val sign = if (scaled < 0) "-" else ""
        val magnitude = kotlin.math.abs(scaled)
        val whole = magnitude / 1000
        val fraction = (magnitude % 1000).toString().padStart(3, '0')
        return "$sign$whole.$fraction"
    }

    // ---- 人物 / 声优 / 制作 ----

    suspend fun voiceCast(bangumiId: Int): VoiceCastPayload = request {
        client.get(url("api/v1/library/$bangumiId/cast"))
    }

    suspend fun productionStaff(bangumiId: Int): ProductionStaffPayload = request {
        client.get(url("api/v1/library/$bangumiId/staff"))
    }

    suspend fun personWorks(personId: Int): PersonWorksPayload = request {
        client.get(url("api/v1/people/$personId/works")) { parameter("profile", "3") }
    }

    // ---- 一起看房间（REST） ----

    suspend fun watchRooms(): WatchRoomsPayload = request { client.get(url("api/v1/watch-rooms")) }

    suspend fun createWatchRoom(request: CreateWatchRoomRequest): WatchRoomPayload = request {
        client.post(url("api/v1/watch-rooms")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun closeWatchRoom(roomId: String): OkResponse = request {
        client.delete(url("api/v1/watch-rooms/${encodePath(roomId)}"))
    }

    suspend fun moveWatchRoom(roomId: String, request: MoveWatchRoomRequest): WatchRoomPayload = request {
        client.post(url("api/v1/watch-rooms/${encodePath(roomId)}/move")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    /** 一起看房间 WS 地址（http→ws / https→wss，ktor Url 的 scheme 恒为小写）。 */
    fun watchRoomWsUrl(roomId: String): String {
        val base = baseUrl.toString().trimEnd('/')
        val root = when {
            base.startsWith("https://") -> "wss://" + base.removePrefix("https://")
            else -> "ws://" + base.removePrefix("http://")
        }
        return "$root/api/v1/watch-rooms/${encodePath(roomId)}/ws"
    }

    /** 建立房间 WS 长连接（会话 Cookie 由既有客户端插件携带）。调用方负责关闭会话。 */
    suspend fun watchRoomSession(roomId: String): ClientWebSocketSession =
        client.webSocketSession {
            // 显式构造 ws(s) URL：字符串形式 url("ws://...") 在 ktor 3 会退回
            // URLBuilder 默认值（localhost:80），这里从 baseUrl 逐字段拷贝。
            url {
                protocol = if (baseUrl.protocol == io.ktor.http.URLProtocol.HTTPS) {
                    io.ktor.http.URLProtocol.WSS
                } else {
                    io.ktor.http.URLProtocol.WS
                }
                host = baseUrl.host
                port = baseUrl.port
                pathSegments = listOf("api", "v1", "watch-rooms", encodePath(roomId), "ws")
            }
            // 长连接必须豁免全局 30s 请求超时，否则会话建立后立即被掐断。
            timeout { requestTimeoutMillis = HttpTimeoutConfig.INFINITE_TIMEOUT_MS }
        }

    // ---- 客户端自动更新 ----

    suspend fun appLatest(): AppLatestPayload = request { client.get(url("api/v1/app/latest")) }

    /** 流式下载安装包：分块回调避免大文件整体进内存；调用方负责落盘与 sha256 校验。 */
    suspend fun downloadAppPackage(url: String, onChunk: (ByteArray) -> Unit) {
        client.prepareGet(url) {
            // 30MB 级安装包：请求级放宽全局 30s 超时。
            timeout { requestTimeoutMillis = 15 * 60 * 1000L }
        }.execute { response ->
            if (response.status.value !in 200..299) {
                throw AniPlayerException.InvalidResponse("安装包下载失败（${response.status.value}）")
            }
            val channel = response.bodyAsChannel()
            while (!channel.isClosedForRead) {
                val packet = channel.readRemaining(256 * 1024)
                while (!packet.exhausted()) {
                    onChunk(packet.readByteArray())
                }
            }
        }
    }

    // ---- 管理员：诊断 / 审计 ----

    suspend fun audit(limit: Int = 120): AuditPayload = request {
        client.get(url("api/v1/audit")) { parameter("limit", limit) }
    }

    /** 诊断负载字段不固定；统一转成字符串 Map 供界面展示。 */
    suspend fun diagnostics(): Map<String, String> {
        val payload = request<JsonElement> { client.get(url("api/v1/diagnostics")) }
        val obj = payload as? kotlinx.serialization.json.JsonObject ?: return emptyMap()
        return obj.mapValues { (_, value) ->
            when (value) {
                is kotlinx.serialization.json.JsonPrimitive -> value.content
                else -> value.toString()
            }.take(120)
        }
    }

    // ---- 二维码登录 ----

    suspend fun qrStart(): QrLoginTicket = request {
        client.post(url("api/v1/auth/qr/start")) { setBody("{}") }
    }

    suspend fun qrInspect(credentials: QrCredentials): QrLoginStatus = request {
        client.post(url("api/v1/auth/qr/inspect")) {
            contentType(ContentType.Application.Json)
            setBody(credentials)
        }
    }

    suspend fun qrApprove(credentials: QrCredentials): QrLoginStatus = request {
        client.post(url("api/v1/auth/qr/approve")) {
            contentType(ContentType.Application.Json)
            setBody(credentials)
        }
    }

    suspend fun qrCancel(credentials: QrCredentials): QrLoginStatus = request {
        client.post(url("api/v1/auth/qr/cancel")) {
            contentType(ContentType.Application.Json)
            setBody(credentials)
        }
    }

    /** 被授权端兑换会话：成功后 Cookie 已写入，返回认证态。 */
    suspend fun qrExchange(credentials: QrCredentials): QrLoginStatus = request {
        client.post(url("api/v1/auth/qr/exchange")) {
            contentType(ContentType.Application.Json)
            setBody(credentials)
        }
    }

    // ---- AI 找番 Agent ----

    suspend fun agentSearch(request: AgentSearchRequest): AgentSearchResponse = request {
        client.post(url("api/v1/discover/ai-search")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun agentBalance(owner: String = ""): app.aniplayer.shared.model.AgentBalance = request {
        val suffix = if (owner.isEmpty()) "" else "/" + encodePath(owner)
        client.get(url("api/v1/agent/tokens" + suffix))
    }

    suspend fun saveAgentBalance(owner: String, limit: Long?): app.aniplayer.shared.model.AgentBalance = request {
        client.put(url("api/v1/agent/tokens/" + encodePath(owner))) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("daily_limit", limit) })
        }
    }

    suspend fun agentRun(runId: String): AgentRunPayload =
        request { client.get(url("api/v1/agent/runs/${encodePath(runId)}")) }

    suspend fun agentRuns(limit: Int = 20): AgentRunsPayload =
        request { client.get(url("api/v1/agent/runs")) { parameter("limit", limit) } }

    suspend fun agentThread(threadId: String): AgentMessagesPayload =
        request { client.get(url("api/v1/agent/threads/${encodePath(threadId)}")) }

    suspend fun agentThreads(): AgentThreadsPayload = request { client.get(url("api/v1/agent/threads")) }

    suspend fun agentUserMemory(): AgentUserMemoryPayload = request {
        client.get(url("api/v1/agent/user-memory"))
    }

    suspend fun addAgentUserMemory(body: AddAgentUserMemoryRequest): AgentUserMemoryPayload = request {
        client.post(url("api/v1/agent/user-memory")) {
            contentType(ContentType.Application.Json)
            setBody(body)
        }
    }

    suspend fun deleteAgentUserMemory(memoryId: String): AgentUserMemoryPayload = request {
        client.delete(url("api/v1/agent/user-memory/${encodePath(memoryId)}"))
    }

    suspend fun clearAgentUserMemory(): AgentUserMemoryPayload = request {
        client.delete(url("api/v1/agent/user-memory"))
    }

    suspend fun agentCancelRun(runId: String): AgentRunPayload = request {
        client.post(url("api/v1/agent/runs/${encodePath(runId)}/cancel")) { setBody("{}") }
    }

    suspend fun agentInterjectRun(runId: String, content: String): AgentRunPayload = request {
        client.post(url("api/v1/agent/runs/${encodePath(runId)}/interject")) {
            contentType(ContentType.Application.Json)
            setBody(kotlinx.serialization.json.buildJsonObject {
                put("content", kotlinx.serialization.json.JsonPrimitive(content))
            })
        }
    }

    suspend fun agentConfirmAction(runId: String, proposalId: String): AgentConfirmResponse = request {
        client.post(url("api/v1/agent/actions/confirm")) {
            contentType(ContentType.Application.Json)
            setBody(kotlinx.serialization.json.buildJsonObject {
                put("run_id", kotlinx.serialization.json.JsonPrimitive(runId))
                put("proposal_id", kotlinx.serialization.json.JsonPrimitive(proposalId))
            })
        }
    }

    // ---- 用户管理 ----

    suspend fun users(): UsersPayload = request { client.get(url("api/users")) }

    suspend fun createUser(request: CreateUserRequest): OkResponse = request {
        client.post(url("api/users")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun updateUser(request: UpdateUserRequest): OkResponse = request {
        client.post(url("api/users/update")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun deleteUser(userId: String): OkResponse = request {
        client.delete(url("api/v1/users/${encodePath(userId)}"))
    }

    // ---- 设置（分节） ----

    /** 读取设置并压平为 section→(field→字符串)。数组/对象字段跳过（界面不编辑）。 */
    suspend fun settings(): Map<String, Map<String, String>> {
        val payload = request<JsonElement> { client.get(url("api/settings")) }
        val root = payload as? kotlinx.serialization.json.JsonObject ?: return emptyMap()
        val out = mutableMapOf<String, MutableMap<String, String>>()
        for ((section, value) in root) {
            val obj = value as? kotlinx.serialization.json.JsonObject ?: continue
            val fields = out.getOrPut(section) { mutableMapOf() }
            for ((field, field_value) in obj) {
                if (field_value is kotlinx.serialization.json.JsonPrimitive) {
                    fields[field] = field_value.content
                }
            }
        }
        return out
    }

    /** 保存一个设置节；fieldsJson 是该节的字段对象 JSON（界面负责类型正确性）。 */
    suspend fun saveSettingsSection(section: String, fieldsJson: String): OkResponse {
        val fields = json.parseToJsonElement(fieldsJson)
        require(fields is kotlinx.serialization.json.JsonObject) { "设置字段必须是 JSON 对象" }
        val body = kotlinx.serialization.json.buildJsonObject { put(section, fields) }
        return request {
            client.post(url("api/settings")) {
                contentType(ContentType.Application.Json)
                setBody(body)
            }
        }
    }

    suspend fun testAi(fieldsJson: String): ConnectivityTestResult = request {
        client.post(url("api/settings/test-ai")) {
            contentType(ContentType.Application.Json)
            setBody(json.parseToJsonElement(fieldsJson))
        }
    }

    suspend fun testDanmaku(): ConnectivityTestResult = request {
        client.post(url("api/settings/test-danmaku")) { setBody("{}") }
    }

    // ---- 媒体目录 ----

    suspend fun mediaRoots(): MediaRootsPayload = request { client.get(url("api/v1/media-roots")) }

    suspend fun createMediaRoot(request: MediaRootRequest): MediaRootPayload = request {
        client.post(url("api/v1/media-roots")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun patchMediaRoot(id: Int, request: MediaRootRequest): MediaRootPayload = request {
        client.patch(url("api/v1/media-roots/$id")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun deleteMediaRoot(id: Int): OkResponse = request {
        client.delete(url("api/v1/media-roots/$id"))
    }

    suspend fun validateMediaRoot(id: Int): Map<String, Boolean> = request {
        client.post(url("api/v1/media-roots/$id/validate")) { setBody("{}") }
    }

    suspend fun scanMediaRoot(id: Int, full: Boolean): OkResponse = request {
        client.post(url("api/v1/media-roots/$id/scan")) {
            parameter("full", full.toString())
            setBody("{}")
        }
    }

    suspend fun storageDirectories(path: String): StorageDirectoriesPayload = request {
        client.get(url("api/v1/storage/directories")) { parameter("path", path) }
    }

    // ---- 刮削审核 ----

    suspend fun scrapeReviews(): ScrapeReviewsPayload = request { client.get(url("api/v1/scrape/reviews")) }

    suspend fun resolveScrapeReview(itemId: Long, request: ScrapeResolveRequest): OkResponse = request {
        client.post(url("api/v1/scrape/reviews/$itemId/resolve")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    // ---- 换源 / 重试 / 上传 ----

    suspend fun replacementOptions(bangumiId: Int, episodes: List<Double>): ReplacementOptionsPayload = request {
        client.get(url("api/replacement/options")) {
            parameter("bangumi_id", bangumiId)
            parameter("scope", if (episodes.size > 1) "selected" else "single")
            parameter("episodes", episodes.joinToString(",") { episodeQuery(it) })
        }
    }

    suspend fun replacementDownload(request: ReplacementDownloadRequest): ReplacementPreviewPayload = request {
        client.post(url("api/replacement/download")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun retryDownload(request: RetryDownloadRequest): OkResponse = request {
        client.post(url("api/retry-download")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun episodeDownloadFull(bangumiId: Int, episode: Double, kind: String = "tv"): EpisodeDownloadStatusFull = request {
        client.get(url("api/v1/library/$bangumiId/episodes/${episodeQuery(episode)}/download")) {
            parameter("kind", kind)
        }
    }

    suspend fun episodeDownloads(bangumiId: Int, selected: List<String>): EpisodeDownloads = request {
        client.get(url("api/v1/library/$bangumiId/episode-downloads")) {
            selected.forEach { parameter("selected", it) }
        }
    }

    suspend fun bulkUploadPlan(request: BulkPlanRequest): BulkUploadPlan = request {
        client.post(url("api/bulk-upload-plan")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    suspend fun uploadPreflight(
        bangumiId: Int,
        episode: Double,
        filename: String,
        size: Long,
        episodeKind: String = "tv",
    ): UploadPreflight = request {
        client.post(url("api/upload-preflight")) {
            contentType(ContentType.Application.Json)
            setBody(kotlinx.serialization.json.buildJsonObject {
                put("mode", kotlinx.serialization.json.JsonPrimitive("episode"))
                put("bangumi_id", kotlinx.serialization.json.JsonPrimitive(bangumiId))
                put("episode", kotlinx.serialization.json.JsonPrimitive(episode))
                put("episode_kind", kotlinx.serialization.json.JsonPrimitive(episodeKind))
                put("filename", kotlinx.serialization.json.JsonPrimitive(filename))
                put("size", kotlinx.serialization.json.JsonPrimitive(size))
                put("content_length", kotlinx.serialization.json.JsonPrimitive(size))
            })
        }
    }

    /** 本地换源直传（单文件，服务器端点为原始字节流）。 */
    suspend fun uploadEpisode(
        bangumiId: Int,
        episode: Double,
        filename: String,
        bytes: ByteArray,
        conflictPolicy: String = "replace",
        confirmSizeMismatch: Boolean = false,
        episodeKind: String = "tv",
    ): OkResponse = request {
        client.post(url("api/upload-episode")) {
            parameter("filename", filename)
            parameter("bangumi_id", bangumiId)
            parameter("episode", episodeQuery(episode))
            parameter("episode_kind", episodeKind)
            parameter("conflict_policy", conflictPolicy)
            if (confirmSizeMismatch) parameter("confirm_size_mismatch", "1")
            contentType(ContentType.Application.OctetStream)
            setBody(bytes)
        }
    }

    /** 分片上传：创建会话。 */
    suspend fun uploadCreate(request: UploadCreateRequest): UploadCreateResponse = request {
        client.post(url("api/v1/uploads")) {
            contentType(ContentType.Application.Json)
            setBody(request)
        }
    }

    /** 分片上传：上传一个分片（0-based index）。 */
    suspend fun uploadChunk(uploadId: String, index: Int, bytes: ByteArray): OkResponse = request {
        client.put(url("api/v1/uploads/${encodePath(uploadId)}/chunks")) {
            parameter("index", index)
            contentType(ContentType.Application.OctetStream)
            setBody(bytes)
        }
    }

    /** 分片上传：完成并进入后台落盘。 */
    suspend fun uploadComplete(uploadId: String): OkResponse = request {
        client.post(url("api/v1/uploads/${encodePath(uploadId)}/complete")) { setBody("{}") }
    }

    /** 上传本地字幕（原始字节流，文件名走查询参数）。 */
    suspend fun uploadSubtitle(bangumiId: Int, episode: Double, file: Int, filename: String, bytes: ByteArray, episodeKind: String = "tv"): OkResponse = request<OkResponse> {
        client.post(url("api/subtitles/upload")) {
            parameter("bangumi_id", bangumiId)
            parameter("episode", episodeQuery(episode))
            parameter("file", file)
            if (episodeKind == "sp") parameter("kind", episodeKind)
            parameter("filename", filename)
            contentType(ContentType.Application.OctetStream)
            setBody(bytes)
        }
    }.also { subtitleCatalogCache.invalidate(mediaCacheKey(bangumiId, episode, file, episodeKind)) }

    suspend fun transcodeStatus(key: String, clientId: String): TranscodeStatus = request {
        client.get(url("api/transcode/status")) {
            parameter("key", key)
            parameter("client_id", clientId)
        }
    }

    suspend fun transcodeHeartbeat(control: TranscodeControl): TranscodeStatus = request {
        client.post(url("api/transcode/heartbeat")) {
            contentType(ContentType.Application.Json)
            setBody(control)
        }
    }

    suspend fun stopTranscode(control: TranscodeControl): OkResponse = request {
        client.post(url("api/transcode/stop")) {
            contentType(ContentType.Application.Json)
            setBody(control)
        }
    }

    // ---- Web 功能补齐接口（访客登录/邀请码注册/手动 RSS/元数据/AI字幕/硬字幕/活跃下载/视觉/管理员）----

    suspend fun guestStatus(): GuestStatusPayload = request {
        client.get(url("api/v1/auth/guest"))
    }

    suspend fun guestLogin(): AuthState {
        clearPlaybackCaches()
        request<AuthState> {
            client.post(url("api/v1/auth/guest")) {
                contentType(ContentType.Application.Json)
                setBody("{}")
            }
        }
        return authState()
    }

    suspend fun sendRegisterEmailCode(inviteCode: String, email: String): EmailCodeResponse = request {
        client.post(url("api/v1/register/email-code")) {
            contentType(ContentType.Application.Json)
            setBody(RegisterEmailCodeRequest(inviteCode = inviteCode, email = email))
        }
    }

    suspend fun registerWithInvite(requestBody: RegisterWithInviteRequest): AuthState {
        clearPlaybackCaches()
        request<JsonElement> {
            client.post(url("api/v1/register")) {
                contentType(ContentType.Application.Json)
                setBody(requestBody)
            }
        }
        return authState()
    }

    suspend fun guestAccess(): GuestAccessPayload = request {
        client.get(url("api/v1/users/guest-access"))
    }

    suspend fun setGuestAccess(enabled: Boolean): GuestAccessPayload = request {
        client.post(url("api/v1/users/guest-access")) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("enabled", enabled) })
        }
    }

    suspend fun invites(): InvitesPayload = request {
        client.get(url("api/v1/invites"))
    }

    suspend fun createInvite(requestBody: CreateInviteRequest): InviteCreatedPayload = request {
        client.post(url("api/v1/invites")) {
            contentType(ContentType.Application.Json)
            setBody(requestBody)
        }
    }

    suspend fun deleteInvite(id: Int): OkResponse = request {
        client.delete(url("api/v1/invites/$id"))
    }

    suspend fun scanAllMediaRoots(full: Boolean = false): OkResponse = request {
        client.post(url("api/v1/media-roots/scan-all")) {
            parameter("full", full.toString())
            setBody("{}")
        }
    }

    suspend fun rescrapeAllMedia(): OkResponse = request {
        client.post(url("api/v1/media-roots/rescrape-all")) { setBody("{}") }
    }

    suspend fun manualRss(requestBody: ManualRssRequest): ManualRssResult = request {
        client.post(url("api/v1/subscriptions/manual-rss")) {
            contentType(ContentType.Application.Json)
            setBody(requestBody)
        }
    }

    suspend fun manualRssList(): ManualRssListResult = request {
        client.get(url("api/v1/subscriptions/manual-rss"))
    }

    suspend fun manualRssUpdate(rssId: Int, requestBody: ManualRssUpdateRequest): OkResponse = request {
        client.patch(url("api/v1/subscriptions/manual-rss/$rssId")) {
            contentType(ContentType.Application.Json)
            setBody(requestBody)
        }
    }

    suspend fun manualRssDelete(rssId: Int): OkResponse = request {
        client.delete(url("api/v1/subscriptions/manual-rss/$rssId"))
    }

    suspend fun patchLibraryMetadata(libraryKey: String, patch: LibraryMetadataPatch): OkResponse = request {
        client.patch(url("api/v1/library/${encodePath(libraryKey)}/metadata")) {
            contentType(ContentType.Application.Json)
            setBody(patch)
        }
    }

    suspend fun uploadLibraryCover(libraryKey: String, filename: String, bytes: ByteArray): OkResponse = request {
        client.post(url("api/v1/library/${encodePath(libraryKey)}/cover")) {
            parameter("filename", filename)
            contentType(ContentType.Application.OctetStream)
            setBody(bytes)
        }
    }

    suspend fun prioritizeEpisode(bangumiId: Int, episode: Double): PrioritizeEpisodeResponse = request {
        client.post(url("api/v1/library/$bangumiId/episodes/${episodeQuery(episode)}/prioritize")) {
            setBody("{}")
        }
    }

    suspend fun aiSubsStatus(bangumiId: Int, episode: Double, file: Int = 0, episodeKind: String = "tv"): AiSubsStatus = request {
        client.get(url("api/v1/aisubs/status")) {
            parameter("bangumi_id", bangumiId)
            parameter("episode", episodeQuery(episode))
            parameter("file", file)
            if (episodeKind == "sp") parameter("episode_kind", episodeKind)
        }
    }

    suspend fun aiSubsSubmit(bangumiId: Int, episode: Double, file: Int = 0, trackIndex: Int? = null, episodeKind: String = "tv"): JobSubmitPayload = request {
        client.post(url("api/v1/aisubs/submit")) {
            contentType(ContentType.Application.Json)
            setBody(AiSubsSubmitRequest(bangumiId = bangumiId, episode = episode, file = file, trackIndex = trackIndex, episodeKind = episodeKind))
        }
    }

    suspend fun aiSubsRetry(jobId: String): OkResponse = request {
        client.post(url("api/v1/aisubs/retry")) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("job_id", jobId) })
        }
    }

    suspend fun hardsubStatus(bangumiId: Int, episode: Double, file: Int = 0, episodeKind: String = "tv"): HardsubStatus = request {
        client.get(url("api/v1/hardsub/status")) {
            parameter("bangumi_id", bangumiId)
            parameter("episode", episodeQuery(episode))
            parameter("file", file)
            if (episodeKind == "sp") parameter("episode_kind", episodeKind)
        }
    }

    suspend fun hardsubSubmit(bangumiId: Int, episode: Double, file: Int = 0, mode: String = "generate", episodeKind: String = "tv"): JobSubmitPayload = request {
        client.post(url("api/v1/hardsub/submit")) {
            contentType(ContentType.Application.Json)
            setBody(HardsubSubmitRequest(bangumiId = bangumiId, episode = episode, file = file, mode = mode, episodeKind = episodeKind))
        }
    }

    suspend fun hardsubRetry(jobId: String): OkResponse = request {
        client.post(url("api/v1/hardsub/retry")) {
            contentType(ContentType.Application.Json)
            setBody(buildJsonObject { put("job_id", jobId) })
        }
    }

    suspend fun activeDownloads(): DownloadsOverview = request {
        client.get(url("api/v1/downloads/active"))
    }

    suspend fun agentVision(): AgentVisionCapability = request {
        client.get(url("api/v1/agent/vision"))
    }

    suspend fun agentJobTrace(jobId: String): AgentJobTracePayload = request {
        client.get(url("api/v1/jobs/${encodePath(jobId)}/agent-trace"))
    }

    private suspend fun clearPlaybackCaches() {
        metadataCache.clear()
        subtitleCatalogCache.clear()
    }

    suspend fun clearSession() {
        clearPlaybackCaches()
        cookies.clear()
    }

    fun absoluteUrl(value: String): String {
        val trimmed = value.trim()
        if (trimmed.startsWith("https://") || trimmed.startsWith("http://")) {
            val candidate = validateMediaUrl(trimmed, insecureHttpAllowed)
            if (!candidate.host.equals(baseUrl.host, ignoreCase = true)) {
                throw AniPlayerException.InvalidResponse("服务端返回了不可信的媒体地址")
            }
            return candidate.toString()
        }
        return url(trimmed.removePrefix("/"))
    }

    override fun close() = client.close()

    private fun url(path: String): String = baseUrl.toString().trimEnd('/') + "/" + path.trimStart('/')

    /** Percent-encodes a single path segment (RFC 3986 unreserved characters stay readable). */
    private fun encodePath(segment: String): String = buildString {
        for (byte in segment.encodeToByteArray()) {
            val ch = byte.toInt().toChar()
            if (ch.isLetterOrDigit() || ch in "-._~") append(ch) else append('%').append(byte.toString(16).uppercase().padStart(2, '0'))
        }
    }

    // The backend parses episode query values with strict int(); integral doubles
    // such as 1.0 must serialize as "1", while fractional specials keep "1.5".
    private fun episodeQuery(value: Double): String {
        require(value.isFinite()) { "episode 序号必须有限" }
        return if (floor(value) == value) value.toLong().toString() else value.toString()
    }

    private suspend inline fun <reified T> request(crossinline block: suspend () -> HttpResponse): T {
        val response = try {
            block()
        } catch (cancelled: CancellationException) {
            // 取消必须原样传播：包装成 Network 会把“调用方主动取消”翻译成
            // 用户可见的“无法连接服务”（关面板/切页打断请求时的虚假报错）。
            throw cancelled
        } catch (error: AniPlayerException) {
            throw error
        } catch (error: Throwable) {
            throw AniPlayerException.Network("无法连接服务，请检查网络后重试", error)
        }
        val body = response.bodyAsText()
        if (response.status.value !in 200..299) {
            val requestId = response.headers["X-Request-ID"] ?: response.headers["x-request-id"]
            val retryAfter = response.headers["Retry-After"]?.toLongOrNull()
            val message = when (response.status) {
                HttpStatusCode.Unauthorized, HttpStatusCode.Forbidden, HttpStatusCode.TooManyRequests ->
                    defaultMessage(response.status, retryAfter)
                else -> if (response.status.value >= 500) {
                    defaultMessage(response.status, retryAfter)
                } else {
                    parseError(body) ?: defaultMessage(response.status, retryAfter)
                }
            }
            if (response.status == HttpStatusCode.Unauthorized) {
                clearSession()
                notifyUnauthorized()
            }
            throw AniPlayerException.Http(
                status = response.status.value,
                requestId = requestId,
                retryAfterSeconds = retryAfter?.coerceAtMost(Int.MAX_VALUE.toLong())?.toInt(),
                userMessage = message,
            )
        }
        return try {
            json.decodeFromString(body)
        } catch (_: SerializationException) {
            throw AniPlayerException.InvalidResponse("服务端响应格式不兼容")
        }
    }

    private fun parseError(body: String): String? = try {
        json.decodeFromString<ApiError>(body).let { it.error ?: it.detail ?: it.message }
    } catch (_: Throwable) {
        null
    }

    private suspend fun notifyUnauthorized() {
        val shouldNotify = unauthorizedMutex.withLock {
            if (notifyingUnauthorized) false else {
                notifyingUnauthorized = true
                true
            }
        }
        if (!shouldNotify) return
        try {
            onUnauthorized()
        } finally {
            unauthorizedMutex.withLock { notifyingUnauthorized = false }
        }
    }

    private fun defaultMessage(status: HttpStatusCode, retryAfter: Long?): String = when (status) {
        HttpStatusCode.Unauthorized -> "登录已过期，请重新登录"
        HttpStatusCode.Forbidden -> "权限不足，请联系管理员升级权限"
        HttpStatusCode.TooManyRequests -> retryAfter?.let { "请求过于频繁，请在 ${it} 秒后重试" } ?: "请求过于频繁，请稍后重试"
        else -> if (status.value >= 500) "服务暂时不可用" else "请求失败（${status.value}）"
    }

    @Serializable
    private data class ApiError(val error: String? = null, val detail: String? = null, val message: String? = null)

    companion object {
        /** Returns a user-facing error message for an invalid server address, or null when acceptable. */
        fun serverAddressError(value: String, allowInsecureHttp: Boolean): String? = try {
            validateBaseUrl(value, allowInsecureHttp)
            null
        } catch (error: IllegalArgumentException) {
            error.message ?: "服务器地址无效"
        } catch (_: Throwable) {
            "服务器地址无效"
        }

        /** Validates and returns the normalized address (trailing slash included). */
        fun normalizeServerAddress(value: String, allowInsecureHttp: Boolean): String =
            validateBaseUrl(value, allowInsecureHttp).toString()

        fun validateBaseUrl(value: String, allowInsecureHttp: Boolean = false): Url {
            val trimmed = value.trim()
            // Ktor's Url parser is lenient with scheme-less input; require an explicit
            // http(s) scheme so garbage like "not a url" fails with a useful message.
            require(trimmed.startsWith("https://", ignoreCase = true) || trimmed.startsWith("http://", ignoreCase = true)) {
                "服务器地址需以 http:// 或 https:// 开头"
            }
            val normalized = trimmed.let { if (it.endsWith('/')) it else "$it/" }
            val url = try { Url(normalized) } catch (error: Throwable) {
                throw IllegalArgumentException("服务器地址无效", error)
            }
            validateMediaUrl(url.toString(), allowInsecureHttp)
            return url
        }

        private fun validateMediaUrl(value: String, allowInsecureHttp: Boolean): Url {
            val url = Url(value)
            val localHost = url.host == "10.0.2.2" || url.host == "127.0.0.1" || url.host == "localhost"
            require(url.protocol.name == "https" || (url.protocol.name == "http" && (allowInsecureHttp || localHost))) {
                "仅允许 HTTPS 地址；明文 HTTP 仅限本机或调试构建"
            }
            return url
        }
    }
}
