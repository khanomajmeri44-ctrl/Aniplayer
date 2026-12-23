package app.aniplayer.platform

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.Signature
import android.net.Uri
import android.os.Build
import androidx.core.content.FileProvider
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.AppRelease
import java.io.File
import java.security.MessageDigest
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/** "0.4.0" / "0.4.0-debug" → [0, 4, 0]；解析失败返回 null。 */
fun parseVersionParts(text: String): List<Int>? {
    val core = text.trim().substringBefore('-').substringBefore('+')
    if (core.isEmpty()) return null
    val parts = core.split('.')
    if (parts.any { it.isEmpty() || it.any { ch -> !ch.isDigit() } }) return null
    return parts.map { it.toIntOrNull() ?: return null }
}

/** 语义版本比较：candidate 严格高于 current 才返回 true。 */
fun isNewerVersion(candidate: String, current: String): Boolean {
    val candidateParts = parseVersionParts(candidate) ?: return false
    val currentParts = parseVersionParts(current) ?: return false
    val size = maxOf(candidateParts.size, currentParts.size)
    for (index in 0 until size) {
        val c = candidateParts.getOrElse(index) { 0 }
        val cur = currentParts.getOrElse(index) { 0 }
        if (c != cur) return c > cur
    }
    return false
}

sealed interface UpdateState {
    data object Idle : UpdateState

    data class Downloading(val version: String, val receivedBytes: Long, val totalBytes: Long) : UpdateState

    /** notes 为本次版本更新内容（服务端 app-releases 侧车 AniPlayer-<version>.md），可能为空串。 */
    data class ReadyToInstall(val version: String, val apk: File, val notes: String = "") : UpdateState

    data class Failed(val message: String) : UpdateState
}

/** 「检查更新」手动入口的结果；自动检查（checkAndDownload）不产生用户可见反馈所以不需要它。 */
sealed interface ManualCheckResult {
    data object UpToDate : ManualCheckResult

    /** 发现新版本并已就绪（搁置过的版本会恢复既有安装包，不重复下载）。 */
    data class Ready(val version: String, val notes: String) : ManualCheckResult

    data class Error(val message: String) : ManualCheckResult
}

/**
 * 客户端自动更新：登录/恢复会话后检查服务端版本清单（/api/v1/app/latest），
 * 有新版本（按 variant 匹配 debug/release）即流式下载到内部存储并做 sha256 校验，
 * 完成后进入 ReadyToInstall，由 UI 弹窗触发系统安装器（Android 要求用户确认安装）。
 */
class AppUpdater(private val context: Context, private val client: AniPlayerClient) {

    private val mutableState = MutableStateFlow<UpdateState>(UpdateState.Idle)
    val state: StateFlow<UpdateState> = mutableState.asStateFlow()

    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    /**
     * 用户选「以后再说」的版本：持久化搁置，同版本永不再打扰，直到服务端
     * 出现更高版本。必须是 Compose 快照状态：弹窗可见性直接读它，普通字段
     * 被点击后不会触发重组，「以后再说」会看起来完全无效（弹窗钉在屏幕上）。
     * checkAndDownload 在后台协程读它同样安全（快照读取任意线程允许）。
     */
    var dismissedVersion: String? by mutableStateOf(prefs.getString(KEY_DISMISSED, null))
        private set

    /** 搁置指定版本：内存状态供弹窗立即消失，同时持久化跨进程生效。 */
    fun dismiss(version: String) {
        dismissedVersion = version
        prefs.edit().putString(KEY_DISMISSED, version).apply()
    }

    private val checkMutex = Mutex()

    // 最近一次检查（含失败）的 elapsedRealtime：供周期复查/回前台触发做最小间隔，
    // 用 elapsedRealtime 而非墙钟，避免用户改时间导致检查风暴或永不复查。
    // 初始为构造时刻：冷启动注册的回前台观察者不得绕过首检 8s 错峰立即抢带宽。
    @Volatile
    private var lastCheckAtMs = android.os.SystemClock.elapsedRealtime()

    /** 距上次检查是否已超过 [maxAgeMs]（从未检查过视为过期）。 */
    fun isCheckStale(maxAgeMs: Long): Boolean =
        android.os.SystemClock.elapsedRealtime() - lastCheckAtMs >= maxAgeMs

    suspend fun checkAndDownload(currentVersionName: String) {
        checkMutex.withLock {
            lastCheckAtMs = android.os.SystemClock.elapsedRealtime()
            // 已就绪但被用户搁置的版本不再挡住后续检查：否则「以后再说」之后
            // 更新的新版本永远不会被下载，直到进程重启。
            val current = mutableState.value
            if (current is UpdateState.ReadyToInstall && current.version != dismissedVersion) return@withLock
            val wantedVariant = if (app.aniplayer.BuildConfig.DEBUG) "debug" else "release"
            val payload = try {
                client.services.appLatest()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                return@withLock
            }
            val release = newestNewerRelease(payload, currentVersionName, wantedVariant) ?: return@withLock
            if (release.version == dismissedVersion) return@withLock
            download(release)
        }
    }

    /**
     * 「关于」页的手动检查：与自动检查共用选择/下载逻辑，但把结果明确反馈给用户。
     * 被搁置过的版本若安装包还在则直接恢复就绪状态（全局弹窗仍被 dismissed 压制，
     * 由「关于」页内联展示），安装包不在了才重新下载。
     */
    suspend fun manualCheck(currentVersionName: String): ManualCheckResult = checkMutex.withLock {
        lastCheckAtMs = android.os.SystemClock.elapsedRealtime()
        val wantedVariant = if (app.aniplayer.BuildConfig.DEBUG) "debug" else "release"
        val payload = try {
            client.services.appLatest()
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (error: Throwable) {
            return@withLock ManualCheckResult.Error(error.message ?: "检查更新失败")
        }
        val release = newestNewerRelease(payload, currentVersionName, wantedVariant)
            ?: return@withLock ManualCheckResult.UpToDate
        download(release)
        return@withLock when (val state = mutableState.value) {
            is UpdateState.ReadyToInstall -> ManualCheckResult.Ready(state.version, state.notes)
            is UpdateState.Failed -> ManualCheckResult.Error(state.message)
            else -> ManualCheckResult.Error("自动更新失败")
        }
    }

    private fun newestNewerRelease(payload: app.aniplayer.shared.model.AppLatestPayload, currentVersionName: String, wantedVariant: String): AppRelease? =
        payload.releases
            .filter { it.variant == wantedVariant && it.version.matches(Regex("[0-9]+([.][0-9]+)*")) }
            .filter { isNewerVersion(it.version, currentVersionName) }
            .maxWithOrNull { left, right ->
                val leftParts = parseVersionParts(left.version).orEmpty()
                val rightParts = parseVersionParts(right.version).orEmpty()
                for (index in 0 until maxOf(leftParts.size, rightParts.size)) {
                    val l = leftParts.getOrElse(index) { 0 }
                    val r = rightParts.getOrElse(index) { 0 }
                    if (l != r) return@maxWithOrNull l - r
                }
                0
            }

    private suspend fun download(release: AppRelease) {
        // 空 sha256 一律拒绝(安全扫描 2026-10-26 MOB-09): 安装是高权限动作,
        // 校验值缺失说明通道配置回退, 不能静默跳过完整性校验直接进安装。
        if (release.sha256.isBlank()) {
            mutableState.value = UpdateState.Failed("更新通道未提供安装包校验值")
            return
        }
        try {
            val target = withContext(Dispatchers.IO) {
                val file = File(File(context.filesDir, UPDATES_DIR), "AniPlayer-${release.version}.apk")
                // Revalidate a previously dismissed package too. A filename is not a version guarantee.
                if (!file.isFile || !matchesRelease(file, release)) {
                    val url = client.services.absoluteUrl(release.downloadUrl)
                    mutableState.value = UpdateState.Downloading(release.version, 0, release.size)
                    publishValidatedFile(file) { staged ->
                        var received = 0L
                        staged.outputStream().buffered().use { output ->
                            client.services.downloadAppPackage(url) { chunk ->
                                received += chunk.size
                                check(release.size <= 0 || received <= release.size) { "安装包大小不匹配" }
                                output.write(chunk)
                                mutableState.value = UpdateState.Downloading(release.version, received, release.size)
                            }
                        }
                        release.verifyApkBytes(staged)
                        verifySignatureMatchesInstalled(staged, release)
                        ensureActive()
                    }
                }
                pruneUpdatePackages(context, release.version)
                file
            }
            mutableState.value = UpdateState.ReadyToInstall(release.version, target, release.notes)
        } catch (cancelled: CancellationException) {
            if (mutableState.value is UpdateState.Downloading) mutableState.value = UpdateState.Idle
            throw cancelled
        } catch (error: Exception) {
            mutableState.value = UpdateState.Failed(error.message ?: "自动更新失败")
        }
    }

    private fun matchesRelease(file: File, release: AppRelease): Boolean = try {
        release.verifyApkBytes(file)
        verifySignatureMatchesInstalled(file, release)
        true
    } catch (_: java.io.IOException) {
        false
    } catch (_: IllegalStateException) {
        false
    }

    /** 清理更新包目录：只保留 keepVersion 的待装安装包, 其余历史版本与 .part 残留全删。
     * 历史版本 APK（24MB+/个）曾在 filesDir/updates 无限累积, 是用户数据膨胀的主因。 */
    private fun pruneUpdatePackages(context: Context, keepVersion: String) {
        val dir = File(context.filesDir, UPDATES_DIR)
        val keepName = "AniPlayer-$keepVersion.apk"
        dir.listFiles()?.forEach { file ->
            if (file.name != keepName && file.isFile &&
                (file.name.startsWith("AniPlayer-") || file.name.startsWith(".incoming-")) &&
                file.extension in setOf("apk", "part")
            ) file.delete()
        }
    }

    /**
     * 安装前签名一致性校验(安全审查 2026-11-05 P2): sha256 只证明「下载的
     * 字节与通道声明一致」, 不能证明「新包与本应用同签名」——通道(服务器/
     * 管理员账号)被攻破时, 攻击者可投递自签名恶意 APK 并附上配套 sha256,
     * 系统安装器只验 APK 自身完整性, 不比对升级包签名。不一致即抛错拒绝
     * 进入 ReadyToInstall。debug 自建的包与 release 通道签名天然不同,
     * 该场景本就不应走应用内更新。
     */
    private fun verifySignatureMatchesInstalled(apk: File, release: AppRelease) {
        val archiveSignatures = archiveSignaturesOf(apk, release)
        if (archiveSignatures.isNullOrEmpty()) {
            throw IllegalStateException("安装包缺少签名信息，已拒绝安装")
        }
        val installedSignatures = installedSignatures()
        if (installedSignatures.isNullOrEmpty()) {
            throw IllegalStateException("无法读取本应用签名，已拒绝安装")
        }
        fun fingerprints(signatures: Array<Signature>) = signatures
            .map { it.toByteArray().sha256Fingerprint() }
            .sorted()
        if (fingerprints(archiveSignatures) != fingerprints(installedSignatures)) {
            throw IllegalStateException("安装包签名与本应用不一致，已拒绝安装")
        }
    }

    private fun installedSignatures(): Array<Signature>? {
        val pm = context.packageManager
        return if (Build.VERSION.SDK_INT >= 28) {
            pm.getPackageInfo(context.packageName, PackageManager.GET_SIGNING_CERTIFICATES)
                .signingInfo?.apkContentsSigners
        } else {
            @Suppress("DEPRECATION")
            pm.getPackageInfo(context.packageName, PackageManager.GET_SIGNATURES).signatures
        }
    }

    private fun archiveSignaturesOf(apk: File, release: AppRelease): Array<Signature>? {
        val pm = context.packageManager
        if (Build.VERSION.SDK_INT >= 28) {
            val info = pm.getPackageArchiveInfo(apk.absolutePath, PackageManager.GET_SIGNING_CERTIFICATES)
            if (info != null) {
                release.verifyIdentity(context.packageName, info.packageName, info.versionName)
                info.signingInfo?.apkContentsSigners?.let { return it }
            }
        }
        @Suppress("DEPRECATION")
        val info = pm.getPackageArchiveInfo(apk.absolutePath, PackageManager.GET_SIGNATURES) ?: return null
        release.verifyIdentity(context.packageName, info.packageName, info.versionName)
        @Suppress("DEPRECATION")
        return info.signatures
    }

    /** 触发系统安装器；未授予「安装未知应用」时先跳系统设置页。 */
    fun install(apk: File): Boolean {
        if (!apk.isFile || apk.length() == 0L) {
            mutableState.value = UpdateState.Idle
            return false
        }
        if (!context.packageManager.canRequestPackageInstalls()) {
            val settings = Intent(
                android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${context.packageName}"),
            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            try {
                context.startActivity(settings)
            } catch (_: android.content.ActivityNotFoundException) {
                mutableState.value = UpdateState.Failed("系统没有可用的安装授权页面")
            } catch (_: SecurityException) {
                mutableState.value = UpdateState.Failed("系统限制了应用安装授权")
            }
            return false
        }
        val uri = try {
            FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", apk)
        } catch (_: IllegalArgumentException) {
            // 安装包被清理（清缓存/卸载重装残留）时 FileProvider 拒绝生成 URI,
            // 直接崩溃不如回落到重新检查下载
            mutableState.value = UpdateState.Idle
            return false
        }
        val intent = Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        return try {
            context.startActivity(intent)
            true
        } catch (_: Exception) {
            // 无可处理 APK 的安装器等场景: 不崩溃, 状态回 Idle 允许重新下载
            mutableState.value = UpdateState.Idle
            false
        }
    }

    /** 已是最新或跳过设置页回来后再次尝试安装。 */
    fun tryInstallCurrent(): Boolean {
        val current = mutableState.value as? UpdateState.ReadyToInstall ?: return false
        return install(current.apk)
    }

    private companion object {
        const val PREFS = "app_updater"
        const val KEY_DISMISSED = "dismissed_version"
        const val UPDATES_DIR = "updates"
    }
}


/** 签名指纹(SHA-256 hex, MOB-S1): 替换 32 位 List.hashCode——密码学比对不接受 2^32 碰撞空间。 */
internal fun ByteArray.sha256Fingerprint(): String =
    MessageDigest.getInstance("SHA-256").digest(this).joinToString("") { "%02x".format(it) }
