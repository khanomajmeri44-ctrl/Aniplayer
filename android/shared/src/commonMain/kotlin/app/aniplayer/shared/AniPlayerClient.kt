package app.aniplayer.shared

import app.aniplayer.shared.network.AniPlayerApi
import app.aniplayer.shared.network.SecureCookieStore
import app.aniplayer.shared.playback.DelayProvider
import app.aniplayer.shared.playback.CoroutineDelayProvider
import app.aniplayer.shared.playback.PlatformPlayer
import app.aniplayer.shared.playback.PlaybackCoordinator
import app.aniplayer.shared.playback.SubtitleDisplayPrefs
import app.aniplayer.shared.repository.ApiRepository
import app.aniplayer.shared.store.AuthStore
import app.aniplayer.shared.store.DetailStore
import app.aniplayer.shared.store.LibraryStore
import app.aniplayer.shared.store.PlaybackStore
import app.aniplayer.shared.store.WatchRoomStore
import app.aniplayer.shared.store.bindWatchRoomPlayback
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class AniPlayerClient(
    baseUrl: String,
    secureCookieStore: SecureCookieStore,
    platformPlayer: PlatformPlayer,
    allowInsecureHttp: Boolean = false,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Default),
    delayProvider: DelayProvider = CoroutineDelayProvider,
    diskCache: app.aniplayer.shared.cache.DiskCache = app.aniplayer.shared.cache.NoDiskCache,
    /** 设备直通判定（安卓 HEVC 硬解等）；null=完全跟随服务端 compatibility_required。 */
    canDirectPlayFile: ((app.aniplayer.shared.model.VideoFile) -> Boolean)? = null,
    /** 直放解码失败（已回退转码）上报，平台层记忆避免反复尝试。 */
    onDirectPlayFailure: ((app.aniplayer.shared.model.VideoFile) -> Unit)? = null,
    /** 用户上次手动选择的字幕语言键（"off"/"zh-0"/…，null=未设置）。 */
    subtitleLanguagePref: () -> String? = { null },
    /** 字幕显示偏好（偏移/位置/字号），默认字幕 VTT 服务端烘参用。 */
    subtitleDisplayPrefs: () -> SubtitleDisplayPrefs = { SubtitleDisplayPrefs() },
) : AutoCloseable {
    private val api: AniPlayerApi
    private val coordinator: PlaybackCoordinator

    /** Normalized base URL (with trailing slash) this client talks to. */
    val baseUrl: String get() = api.baseUrl.toString()

    /** 新功能页面（发现/任务/我的/播放器扩展面板）直接使用的 REST 端点集合。 */
    val services: AniPlayerApi get() = api

    /** 冷启动即时渲染的响应缓存（stale-while-revalidate）。 */
    val cache: app.aniplayer.shared.cache.ResponseCache =
        app.aniplayer.shared.cache.ResponseCache(diskCache)

    private suspend fun <T> cached(
        key: String,
        serializer: kotlinx.serialization.KSerializer<T>,
        onCached: (T) -> Unit,
        fetch: suspend () -> T,
    ): T {
        // DiskCache 是同步文件 IO。这些 Hydrated 入口常被 UI 协程（Main）直接调用，
        // 大 JSON（progress/catalog/mikan）读盘实测可达数百毫秒——读写一律离开
        // 调用方线程；用 Default 而非 IO，保证 common 代码在 iOS 也可用。
        val cached = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Default) {
            cache.get(key, serializer)
        }
        cached?.let { onCached(it.value) }
        val fresh = fetch()
        kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Default) {
            cache.put(key, fresh, serializer)
        }
        return fresh
    }

    /** 观看进度：先回调缓存补水，再返回网络最新结果并写缓存。 */
    suspend fun watchProgressHydrated(onCached: (app.aniplayer.shared.model.WatchProgressPayload) -> Unit): app.aniplayer.shared.model.WatchProgressPayload =
        cached("progress:v1", app.aniplayer.shared.model.WatchProgressPayload.serializer(), onCached) { services.watchProgress() }

    /** 偏好设置：先回调缓存补水，再返回网络最新结果并写缓存。 */
    suspend fun preferencesHydrated(onCached: (app.aniplayer.shared.model.PreferencesPayload) -> Unit): app.aniplayer.shared.model.PreferencesPayload =
        cached("prefs:v1", app.aniplayer.shared.model.PreferencesPayload.serializer(), onCached) { services.preferences() }

    /** 发现页列表（日历或搜索）缓存补水。 */
    suspend fun mikanListingHydrated(
        day: String,
        query: String,
        onCached: (app.aniplayer.shared.model.MikanListPayload) -> Unit,
    ): app.aniplayer.shared.model.MikanListPayload {
        val key = if (query.isBlank()) "mikan:calendar:$day:v1" else "mikan:search:$query:v1"
        return cached(key, app.aniplayer.shared.model.MikanListPayload.serializer(), onCached) {
            if (query.isBlank()) services.mikanCalendar(day) else services.mikanSearch(query)
        }
    }

    val authStore: AuthStore
    val libraryStore: LibraryStore
    val detailStore: DetailStore
    val playbackStore: PlaybackStore
    val watchRoomStore: WatchRoomStore

    /**
     * 401 广播在 init 末尾才绑定：api 构造早于各 store，若回调直接引用
     * 尚未赋值的属性，构造期间的一次意外 401 会触发 NPE。经此中转，
     * 未完成装配时 401 只处理 Cookie 清理（api 内部），不触碰 store。
     */
    private var unauthorizedHandler: (suspend () -> Unit)? = null

    init {
        api = AniPlayerApi(
            baseUrl = baseUrl,
            secureCookieStore = secureCookieStore,
            onUnauthorized = { unauthorizedHandler?.invoke() },
            allowInsecureHttp = allowInsecureHttp,
        )
        val repository = ApiRepository(api)
        watchRoomStore = WatchRoomStore(api, scope)
        authStore = AuthStore(repository, scope)
        libraryStore = LibraryStore(repository, scope, cache)
        detailStore = DetailStore(repository, scope, repository, cache)
        coordinator = PlaybackCoordinator(
            detailStore.observingProgress(repository), platformPlayer, scope, delayProvider,
            canDirectPlayFile = canDirectPlayFile,
            onDirectPlayFailure = onDirectPlayFailure,
            clientTranscodeAllowed = {
                watchRoomStore.state.value.role == null && api.preferences().preferences.playerClientTranscode != false
            },
            subtitleLanguagePref = subtitleLanguagePref,
            subtitleDisplayPrefs = subtitleDisplayPrefs,
            onSessionExpired = {
                authStore.handleUnauthorized()
                watchRoomStore.handleUnauthorized()
                libraryStore.clear()
                detailStore.clear()
                cache.clear()
            },
        )
        playbackStore = PlaybackStore(coordinator)
        bindWatchRoomPlayback(watchRoomStore, playbackStore, scope)
        unauthorizedHandler = {
            authStore.handleUnauthorized()
            coordinator.handleUnauthorized()
            watchRoomStore.handleUnauthorized()
            libraryStore.clear()
            detailStore.clear()
            // 会话失效/换账号后，磁盘补水不得再给新会话返回上一个账号的进度、片库
            // 或绑定邮箱等数据。
            cache.clear()
        }
        scope.launch {
            api.initialize()
            authStore.restoreSession()
        }
    }

    fun login(username: String, password: String) = authStore.login(username, password)
    fun logout() {
        scope.launch {
            watchRoomStore.leave()
            coordinator.shutdown()
            libraryStore.clear()
            detailStore.clear()
            // 登出即清空响应缓存：同设备换账号登录时不能先闪出上一个账号的数据。
            cache.clear()
            authStore.logoutNow()
        }
    }
    fun restoreSession() = authStore.restoreSession()

    override fun close() {
        scope.launch {
            watchRoomStore.leave()
            coordinator.shutdown()
            api.close()
            scope.cancel()
        }
    }
}
