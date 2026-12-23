package app.aniplayer.platform

import android.content.Context
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.snapshots.SnapshotStateMap
import java.util.concurrent.atomic.AtomicBoolean
import java.io.IOException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request

/**
 * 主题启动图按需下载：从服务器 `/static/splash/splash_<key>.png` 流式下载到
 * `.part` 临时文件（实时进度 0-100）, 完成后原子落盘。12 张图不打包进 APK,
 * 切换到对应主题（或启动图卡手动触发）时才下载一次, 之后冷启动直接用本地缓存。
 */
object SplashThemeSync {

    enum class Status { Idle, Downloading, Done, Failed }

    data class State(val status: Status = Status.Idle, val progress: Int = 0)

    /** key（调色板小写名）→ 下载状态, Compose 可观察（设置页进度条直接读）。 */
    val states: SnapshotStateMap<String, State> = mutableStateMapOf()

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val http = OkHttpClient.Builder().build()

    fun stateOf(key: String): State = states[key] ?: State()

    /** 已下载完成的调色板是否具备（用于启动页解析）。 */
    fun isReady(key: String, context: Context): Boolean =
        stateOf(key).status == Status.Done || SplashImageStore.hasTheme(context, key)

    private val bulkDownloading = AtomicBoolean()

    /** 后台顺序补齐全部缺失的官方启动图（随机模式开启时调用一次）。 */
    fun downloadMissingAll(context: Context, baseUrl: String) {
        if (!bulkDownloading.compareAndSet(false, true)) return
        scope.launch {
            try {
                SplashImageStore.SPLASH_KEYS.forEach { key ->
                    if (!SplashImageStore.hasTheme(context, key) && states[key]?.status != Status.Downloading) {
                        download(context, baseUrl, key)
                        // 等这一张结束再下一张, 避免并发抢占。
                        while (states[key]?.status == Status.Downloading) {
                            kotlinx.coroutines.delay(200)
                        }
                    }
                }
            } finally {
                bulkDownloading.set(false)
            }
        }
    }

    /** 触发下载（幂等：同 key 下载中不重复发起）。完成后自动刷新生效。 */
    @Synchronized
    fun download(context: Context, baseUrl: String, key: String) {
        if (!SplashImageStore.validThemeKey(key)) return
        if (states[key]?.status == Status.Downloading) return
        states[key] = State(Status.Downloading, 0)
        scope.launch {
            runCatching {
                val url = baseUrl.trimEnd('/') + "/static/splash/splash_$key.png"
                val request = Request.Builder().url(url).build()
                http.newCall(request).execute().use { response ->
                    if (!response.isSuccessful) throw IOException("HTTP ${response.code}")
                    val body = response.body ?: throw IOException("empty body")
                    val total = body.contentLength()
                    var read = 0L
                    publishValidatedFile(SplashImageStore.themeFile(context, key)) { tmp ->
                        tmp.outputStream().use { output ->
                            body.byteStream().use { input ->
                                val buffer = ByteArray(64 * 1024)
                                while (true) {
                                    val n = input.read(buffer)
                                    if (n < 0) break
                                    output.write(buffer, 0, n)
                                    read += n
                                    if (total > 0) {
                                        states[key] = State(
                                            Status.Downloading,
                                            ((read * 100) / total).toInt().coerceIn(0, 99),
                                        )
                                    }
                                }
                            }
                        }
                        if (total >= 0 && read != total) throw IOException("incomplete download")
                        SplashImageStore.validateImage(tmp)
                    }
                }
                states[key] = State(Status.Done, 100)
            }.onFailure { error ->
                states[key] = State(Status.Failed, 0)
                android.util.Log.w("SplashThemeSync", "download splash_$key failed", error)
            }
        }
    }
}
