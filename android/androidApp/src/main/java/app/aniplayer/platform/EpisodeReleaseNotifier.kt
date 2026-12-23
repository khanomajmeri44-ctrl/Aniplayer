package app.aniplayer.platform

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import app.aniplayer.MainActivity
import app.aniplayer.R
import app.aniplayer.config.ServerAddressStore
import app.aniplayer.shared.model.EpisodeReleaseNotification
import app.aniplayer.shared.network.AniPlayerApi
import app.aniplayer.shared.platform.AndroidSecureCookieStore
import kotlin.math.roundToLong

/** 追番新集系统通知: 拉取服务端 feed, 对未提醒过的条目发系统通知(点击进详情页)。 */
object EpisodeReleaseNotifier {
    const val EXTRA_OPEN_BANGUMI_ID = "open_bangumi_id"
    const val CHANNEL_ID = "episode_releases"

    private var cachedApi: AniPlayerApi? = null
    private var cachedBaseUrl: String? = null

    /** 按服务器地址缓存通知专用客户端；换服务器时关闭旧实例。 */
    private fun apiFor(context: Context, baseUrl: String): AniPlayerApi = synchronized(this) {
        val existing = cachedApi
        if (existing != null && cachedBaseUrl == baseUrl) return existing
        existing?.close()
        cachedBaseUrl = baseUrl
        AniPlayerApi(
            baseUrl,
            AndroidSecureCookieStore(context.applicationContext),
            allowInsecureHttp = app.aniplayer.BuildConfig.DEBUG,
        ).also { cachedApi = it }
    }

    fun ensureChannel(context: Context) {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "追番更新", NotificationManager.IMPORTANCE_DEFAULT).apply {
                description = "在追的番剧有新剧集时提醒"
            },
        )
    }

    /** API 33+ 需要 POST_NOTIFICATIONS 运行时授权; 更早版本默认可发(用户可在系统设置关)。 */
    fun hasPermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
        return ContextCompat.checkSelfPermission(
            context, Manifest.permission.POST_NOTIFICATIONS,
        ) == PackageManager.PERMISSION_GRANTED
    }

    /** 拉取通知 feed 并对未提醒过的条目发系统通知; 返回本次新提醒的条目 id。 */
    suspend fun fetchAndPost(context: Context): List<String> {
        val appContext = context.applicationContext
        if (!NotificationPrefs.enabled(appContext)) return emptyList()
        if (!hasPermission(appContext)) {
            println("[EpisodeRelease] skipped: notification permission not granted")
            return emptyList()
        }
        ensureChannel(appContext)
        val stored = ServerAddressStore(appContext).load()
        val baseUrl = app.aniplayer.config.ServerEndpoint.select(
            stored, app.aniplayer.BuildConfig.API_BASE_URL, app.aniplayer.BuildConfig.DEBUG,
        ) ?: return emptyList()
        // 复用同一个 API/连接池：此前每次前台检查都新建 Ktor 客户端再 close，
        // 等于每次回前台都重做一次 TCP/TLS 握手并唤醒射频。
        val api = apiFor(appContext, baseUrl)
        val notified: List<EpisodeReleaseNotification> =
            api.notifications().items.filter { entry ->
                !NotificationPrefs.notifiedIds(appContext).contains(entry.id)
            }
        if (notified.isEmpty()) {
            println("[EpisodeRelease] checked: nothing new (base=$baseUrl)")
            return emptyList()
        }
        val manager = appContext.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        for (entry in notified) {
            manager.notify(entry.id.hashCode(), buildNotification(appContext, entry))
        }
        NotificationPrefs.markNotified(appContext, notified.map { it.id })
        println("[EpisodeRelease] posted ${notified.size} notification(s): ${notified.map { it.id }}")
        return notified.map { it.id }
    }

    private fun buildNotification(context: Context, entry: EpisodeReleaseNotification): android.app.Notification {
        val episodeText = when (val size = entry.episodes.size) {
            0 -> "有剧集更新"
            1 -> "第 ${trimNumber(entry.episodes.first())} 集已更新"
            else -> "第 " + entry.episodes.take(6).joinToString("、") { trimNumber(it) } + (if (size > 6) " 等 $size 集" else "") + " 已更新"
        }
        val bangumiId = entry.bangumiId ?: 0
        val intent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra(EXTRA_OPEN_BANGUMI_ID, bangumiId)
        }
        val contentIntent = PendingIntent.getActivity(
            context,
            entry.id.hashCode(),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_episode_release)
            .setContentTitle(entry.title.ifBlank { "追番更新" })
            .setContentText(episodeText)
            .setStyle(NotificationCompat.BigTextStyle().bigText(episodeText))
            .setContentIntent(contentIntent)
            .setAutoCancel(true)
            .build()
    }

    private fun trimNumber(value: Double): String {
        val rounded = (value * 10).roundToLong() / 10.0
        return if (rounded == rounded.toLong().toDouble()) rounded.toLong().toString() else rounded.toString()
    }
}
