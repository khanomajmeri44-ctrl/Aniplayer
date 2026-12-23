package app.aniplayer

import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.PowerManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.ProcessLifecycleOwner
import app.aniplayer.config.ServerAddressStore

import app.aniplayer.platform.AndroidDiskCache
import app.aniplayer.playback.AndroidPlatformPlayer
import app.aniplayer.playback.PlayerScreenOffResume
import app.aniplayer.shared.AniPlayerClient
import kotlin.math.roundToInt
import app.aniplayer.shared.network.AniPlayerApi

import app.aniplayer.shared.platform.AndroidSecureCookieStore
import app.aniplayer.ui.AniPlayerApp
import app.aniplayer.ui.theme.AniPlayerTheme
import coil3.request.crossfade
import kotlinx.coroutines.launch
import okio.Path.Companion.toPath

class MainActivity : ComponentActivity() {
    private lateinit var platformPlayer: AndroidPlatformPlayer
    private lateinit var cookieStore: AndroidSecureCookieStore
    private lateinit var serverAddresses: ServerAddressStore
    private lateinit var lastUserPrefs: android.content.SharedPreferences
    private var clientState by mutableStateOf<AniPlayerClient?>(null)

    /** 上次登录用户（乐观恢复）：冷启动跳过会话恢复等待，直接进主界面，鉴权后台校验。 */
    private var optimisticUser by mutableStateOf<app.aniplayer.shared.model.User?>(null)

    /** Compose 侧读取：是否处于画中画（决定播放器是否切换为极简 UI）。 */
    private var inPictureInPicture by mutableStateOf(false)

    /** 通知点击深度链接：待打开的番剧 id（>0 时由 AniPlayerApp 消费并清零）。 */
    private var pendingDetailId by mutableStateOf(0)

    /** 前台生命周期作用域：回前台即时检查追番新集提醒。 */
    private val appScope = kotlinx.coroutines.MainScope()

    /** 追番更新提醒的通知权限申请：注册须在 RESUMED 前（onCreate 内）。 */
    private lateinit var notificationPermissionLauncher: androidx.activity.result.ActivityResultLauncher<String>

    /**
     * 锁屏(灭屏)即暂停：部分 ROM 的 onStop 在锁屏路径上迟到/丢失，系统
     * SCREEN_OFF 广播在电源键按下瞬间到达，不依赖生命周期时序，确定性兜底。
     * 画中画下同样生效——锁屏即停止观看。
     */
    private val screenOffResume = PlayerScreenOffResume()
    private val screenOffReceiver = object : android.content.BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            when (intent?.action) {
                Intent.ACTION_SCREEN_OFF -> {
                    screenOffResume.recordScreenOff()
                    clientState?.playbackStore?.onBackground()
                }
                Intent.ACTION_SCREEN_ON, Intent.ACTION_USER_PRESENT -> resumePlaybackAfterScreenOff()
            }
        }
    }

    private val processObserver = object : DefaultLifecycleObserver {
        override fun onStop(owner: LifecycleOwner) {
            // 进入画中画后 activity 可见性降级会触发进程级 ON_STOP；
            // 小窗中必须继续播放，跳过后台暂停逻辑。
            if (!isInPictureInPictureMode()) {
                clientState?.playbackStore?.onBackground()
                // 推迟的桌面图标翻转（切主题时只记录 pending）：退到后台才执行,
                // HyperOS 等对前台运行中的包改 LAUNCHER alias 会直接杀进程。
                app.aniplayer.platform.AppIconSwitcher.applyPending(applicationContext)
            }
        }

        override fun onStart(owner: LifecycleOwner) {
            // 切回前台：保活路径下 Ready+暂停 → play() 毫秒级续播；
            // 进程被杀重建时状态为 Idle，此处为无操作，回退到既有自动重开。
            if (!screenOffResume.pending && !isInPictureInPictureMode()) {
                clientState?.playbackStore?.onForeground()
            }
            // 追番新集提醒：回前台立即补查一次（WorkManager 周期间隔内的新集尽快提示）。
            if (app.aniplayer.platform.NotificationPrefs.enabled(applicationContext)) {
                appScope.launch {
                    runCatching {
                        app.aniplayer.platform.EpisodeReleaseNotifier.fetchAndPost(applicationContext)
                    }.onFailure {
                        println("[EpisodeRelease] foreground check failed: $it")
                    }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        resumePlaybackAfterScreenOff(isActivityResumed = true)
    }

    private fun resumePlaybackAfterScreenOff(
        isActivityResumed: Boolean = lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED),
    ) {
        if (!screenOffResume.pending) return
        val interactive = getSystemService(PowerManager::class.java).isInteractive
        val unlocked = !getSystemService(KeyguardManager::class.java).isKeyguardLocked
        val visiblePip = isInPictureInPictureMode() && lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)
        if (screenOffResume.takeResume(interactive && unlocked, visiblePip, isActivityResumed)) {
            clientState?.playbackStore?.onForeground()
        }
    }

    /** 播放器控制栏调用：进入画中画小窗（API 26+，minSdk 26 直接可用）。 */
    fun enterPictureInPictureVideo() {
        println("[PiP] enter requested, state=${lifecycle.currentState}, inPip=$inPictureInPicture")
        val params = android.app.PictureInPictureParams.Builder()
            .setAspectRatio(android.util.Rational(16, 9))
            .build()
        runCatching { enterPictureInPictureMode(params) }
            .onFailure { println("[PiP] enter failed: $it") }
        println("[PiP] enter call returned, inPip=$inPictureInPicture")
    }

    override fun onPictureInPictureModeChanged(isInPictureInPictureMode: Boolean, newConfig: android.content.res.Configuration) {
        inPictureInPicture = isInPictureInPictureMode
        super.onPictureInPictureModeChanged(isInPictureInPictureMode, newConfig)
        if (isInPictureInPictureMode) resumePlaybackAfterScreenOff()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Debug 构建开 StrictMode：主线程磁盘/网络访问会打 "StrictMode policy violation"，
        // 用于持续发现新增的主线程 IO（只记录不崩溃，release 不启用）。
        if (app.aniplayer.BuildConfig.DEBUG) {
            android.os.StrictMode.setThreadPolicy(
                android.os.StrictMode.ThreadPolicy.Builder()
                    .detectDiskReads()
                    .detectDiskWrites()
                    .detectNetwork()
                    .penaltyLog()
                    .build(),
            )
            android.os.StrictMode.setVmPolicy(
                android.os.StrictMode.VmPolicy.Builder()
                    .detectLeakedClosableObjects()
                    .penaltyLog()
                    .build(),
            )
        }
        // Xiaomi HyperOS / Android 15+ 强制 edge-to-edge：显式声明不避让系统栏，
        // 由 Compose inset 精确处理；挖孔屏允许内容进入短边区域。
        androidx.core.view.WindowCompat.setDecorFitsSystemWindows(window, false)
        app.aniplayer.platform.AppSystemBars.apply(window, window.decorView)
        // LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES 需要 API 28；更早版本
        // 无挖孔概念，保持系统默认即可。
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.P) {
            window.attributes.layoutInDisplayCutoutMode =
                android.view.WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
        }
        // 首帧前加载用户所选主题色与自适应布局模式（SharedPreferences 读取, 同步完成）
        app.aniplayer.ui.theme.ThemeState.init(this)
        app.aniplayer.ui.theme.AdaptiveLayoutPrefs.init(this)
        // 停用旧版「海湾夜色一键切换」残留的弃用启动图（一次性迁移, 首帧前生效）
        app.aniplayer.platform.SplashImageStore.migrateLegacySeaside(this)
        cookieStore = AndroidSecureCookieStore(this)
        platformPlayer = AndroidPlatformPlayer(this, cookieStore)
        serverAddresses = ServerAddressStore(this)
        lastUserPrefs = getSharedPreferences("aniplayer_last_user", Context.MODE_PRIVATE)
        optimisticUser = lastUserPrefs.getString("user", null)?.let { json ->
            runCatching {
                kotlinx.serialization.json.Json { ignoreUnknownKeys = true }
                    .decodeFromString(app.aniplayer.shared.model.User.serializer(), json)
            }.getOrNull()
        }
        clientState = initialServerUrl()?.let(::buildClient)
        // 追番新集提醒: 幂等注册周期后台检查(KEEP), 通知点击经 extra 深链进详情页。
        app.aniplayer.platform.EpisodeReleaseWorker.schedule(this)
        notificationPermissionLauncher = registerForActivityResult(
            androidx.activity.result.contract.ActivityResultContracts.RequestPermission(),
        ) { granted ->
            println("[EpisodeRelease] permission request result: granted=$granted")
        }
        pendingDetailId = intent?.getIntExtra(
            app.aniplayer.platform.EpisodeReleaseNotifier.EXTRA_OPEN_BANGUMI_ID, 0,
        ) ?: 0
        ProcessLifecycleOwner.get().lifecycle.addObserver(processObserver)
        // 锁屏自动暂停兜底: SCREEN_OFF 广播先于/独立于 onStop 到达。
        androidx.core.content.ContextCompat.registerReceiver(
            this,
            screenOffReceiver,
            android.content.IntentFilter().apply {
                addAction(Intent.ACTION_SCREEN_OFF)
                addAction(Intent.ACTION_SCREEN_ON)
                addAction(Intent.ACTION_USER_PRESENT)
            },
            androidx.core.content.ContextCompat.RECEIVER_NOT_EXPORTED,
        )
        setupCoilImageLoader()
        // 追番更新提醒开启但缺通知权限: 每次启动申请一次(API 33+)。
        if (clientState != null) maybeRequestNotificationPermission()
        setContent {
            AniPlayerTheme {
                val client = clientState
                if (client == null) {
                    app.aniplayer.ui.ServerSetupScreen { url ->
                        switchServer(url)
                        maybeRequestNotificationPermission()
                    }
                    return@AniPlayerTheme
                }
                // Keyed by client so a server switch resets screens and stores cleanly.
                key(client) {
                    AniPlayerApp(
                        client,
                        platformPlayer,
                        ::switchServer,
                        inPictureInPicture = inPictureInPicture,
                        onEnterPip = ::enterPictureInPictureVideo,
                        optimisticUser = optimisticUser,
                        pendingDetailId = pendingDetailId,
                        onConsumeDetailNavigation = { pendingDetailId = 0 },
                        onOptimisticUser = { user ->
                            optimisticUser = user
                            lastUserPrefs.edit().putString(
                                "user",
                                user?.let {
                                    kotlinx.serialization.json.Json {
                                        ignoreUnknownKeys = true; explicitNulls = false
                                    }.encodeToString(app.aniplayer.shared.model.User.serializer(), it)
                                },
                            )?.apply()
                        },
                    )
                }
            }
        }
    }

    /**
     * 图片加载与 API 共用同一套 OkHttp 配置（会话 Cookie、超时）。
     * Coil 默认自建的无状态客户端无法携带会话，部分服务器静态资源会因此拒绝加载。
     * setSafe 在单例已被创建后调用会抛 IllegalStateException——触发路径有二：
     * 深色模式/语言/密度变化重建 Activity 二次走 onCreate（不在 configChanges 里）；
     * 或同进程先有其他 Coil 调用经 get() 建了默认单例（instrumentation 实测崩溃）。
     * 此时改用 setUnsafe 强制覆盖，保证生效单例恒为带会话 Cookie 的配置。
     */
    private fun setupCoilImageLoader() {
        if (imageLoaderConfigured) return
        val factory = coil3.SingletonImageLoader.Factory { appContext ->
            val callFactory = okhttp3.OkHttpClient.Builder()
                .cookieJar(cookieStore)
                .connectTimeout(java.time.Duration.ofSeconds(10))
                .readTimeout(java.time.Duration.ofSeconds(20))
                .build()
            coil3.ImageLoader.Builder(appContext)
                .components {
                    add(coil3.network.okhttp.OkHttpNetworkFetcherFactory(callFactory = callFactory))
                }
                // 磁盘缓存集封面/海报: 二次进详情 0 网络等待(服务端缩略图带 immutable 缓存头)。
                .diskCache {
                    coil3.disk.DiskCache.Builder()
                        // 必须用 okio 公开 API 直构 Path：旧实现反射 methods.first{ it.name=="get" }
                    // 查 Path.Companion.get——R8 混淆后 okio 方法名被改，first 查不到抛
                    // NoSuchElementException，release 端 ImageLoader 工厂每次构造即失败、
                    // 全部封面/头像显示占位图（1.8.0 起）。String.toPath() 是稳定公开扩展。
                    .directory(appContext.cacheDir.resolve("image_cache").absolutePath.toPath())
                        .maxSizeBytes(64L * 1024 * 1024)
                        .build()
                }
                .crossfade(true)
                .build()
        }
        runCatching { coil3.SingletonImageLoader.setSafe(factory) }
            .onFailure { coil3.SingletonImageLoader.setUnsafe(factory) }
        imageLoaderConfigured = true
    }

    private fun initialServerUrl(): String? = app.aniplayer.config.ServerEndpoint.select(
        serverAddresses.load(), BuildConfig.API_BASE_URL, BuildConfig.DEBUG,
    )

    private fun buildClient(url: String): AniPlayerClient {
        // 预热字幕相关 SharedPreferences：首次 getSharedPreferences 是磁盘加载，
        // 冷启动时在播放 open 的关键路径上实测可拖 ~900ms（显示偏好 provider 读取）。
        // 构造客户端时（启动图期间）先触碰一次，之后 provider 全是内存读。
        runCatching {
            app.aniplayer.platform.PlaybackDisplayPrefs.subtitleOffset(this)
            app.aniplayer.subtitle.loadSubtitlePref(this)
        }
        return AniPlayerClient(
            url,
            cookieStore,
            platformPlayer,
            allowInsecureHttp = BuildConfig.DEBUG,
            diskCache = AndroidDiskCache(this),
            // 设备直通：HEVC 等硬解可用时直放原片（原画+免转码等待），失败由协调器转码兜底。
            canDirectPlayFile = { file -> app.aniplayer.platform.DirectPlayCapability.canDirectPlay(file) },
            onDirectPlayFailure = { file -> app.aniplayer.platform.DirectPlayCapability.markDirectPlayFailed(file) },
            // 默认字幕在 open 时并行解析（协调器），与 UI 面板共用同一份本地偏好。
            subtitleLanguagePref = { app.aniplayer.subtitle.loadSubtitlePref(applicationContext) },
            subtitleDisplayPrefs = {
                app.aniplayer.shared.playback.SubtitleDisplayPrefs(
                    offsetSeconds = app.aniplayer.platform.PlaybackDisplayPrefs.subtitleOffset(applicationContext).toDouble(),
                    linePercent = app.aniplayer.platform.PlaybackDisplayPrefs.subtitleLine(applicationContext).roundToInt(),
                    sizePercent = app.aniplayer.platform.PlaybackDisplayPrefs.subtitleSize(applicationContext).roundToInt(),
                )
            },
        )
    }

    /** Replaces the active client so requests target the entered server; returns the new client. */
    private fun switchServer(url: String): AniPlayerClient {
        val normalized = AniPlayerApi.normalizeServerAddress(url, BuildConfig.DEBUG)
        serverAddresses.save(normalized)
        val previous = clientState
        previous?.close()
        // 换服务器：先停掉旧客户端，再在 IO 线程清掉旧服务器的响应缓存
        // （进度/片库/绑定态）。switchServer 由 Compose 点击回调（主线程）调用，
        // 这里绝不能同步清目录。
        appScope.launch(kotlinx.coroutines.Dispatchers.IO) {
            runCatching { AndroidDiskCache(this@MainActivity).clear() }
        }
        val fresh = buildClient(normalized)
        clientState = fresh
        return fresh
    }

    /** 追番更新提醒开启且未授权时申请通知权限(API 33+; 更早版本默认可发无需申请)。 */
    private fun maybeRequestNotificationPermission() {
        if (android.os.Build.VERSION.SDK_INT < android.os.Build.VERSION_CODES.TIRAMISU) return
        if (!app.aniplayer.platform.NotificationPrefs.enabled(this)) return
        if (app.aniplayer.platform.EpisodeReleaseNotifier.hasPermission(this)) return
        println("[EpisodeRelease] requesting POST_NOTIFICATIONS at launch")
        notificationPermissionLauncher.launch(android.Manifest.permission.POST_NOTIFICATIONS)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        // 通知点击(singleTop 复用栈顶): 读取待打开番剧, Compose 侧消费后清零。
        pendingDetailId = intent.getIntExtra(
            app.aniplayer.platform.EpisodeReleaseNotifier.EXTRA_OPEN_BANGUMI_ID, 0,
        )
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        // HyperOS 4 / 部分 ROM 在窗口失焦（对话框、切后台）后会恢复系统栏；
        // 恢复透明融合或横屏播放隐藏策略，播放器按方向处理底部导航栏。
        if (hasFocus) {
            app.aniplayer.platform.AppSystemBars.apply(window, window.decorView)
            app.aniplayer.platform.PlayerImmersive.reapply()
        }
    }

    override fun onDestroy() {
        runCatching { unregisterReceiver(screenOffReceiver) }
        ProcessLifecycleOwner.get().lifecycle.removeObserver(processObserver)
        clientState?.close()
        platformPlayer.destroy()
        super.onDestroy()
    }

    companion object {
        /** Coil 单例只配置一次；Activity 重建（uiMode/locale/density 变化）时复用既有单例。 */
        @Volatile
        private var imageLoaderConfigured = false
    }
}
