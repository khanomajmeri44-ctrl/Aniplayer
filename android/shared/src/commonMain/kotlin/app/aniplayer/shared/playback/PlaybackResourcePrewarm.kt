package app.aniplayer.shared.playback

import app.aniplayer.shared.network.AniPlayerApi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 详情页播放资源预热：用户在详情页浏览「继续播放」目标集时，把点击后才会
 * 触发的重资源提前拉进服务端缓存——
 *
 * - 弹幕 GET /api/v1/danmaku：冷链是上游 dandan provider 匹配 + 标题搜索 +
 *   评论 API/CDN（生产实测合计 10s+，纯外部网络）。服务端按 match/comments
 *   分键加锁：点击后播放页的真实请求与在途预热在锁上汇合，不会重复上游
 *   工作；命中后走 30 天缓存。
 * - 默认软字幕整轨 VTT GET /api/subtitles/vtt：冷提取是存储整轨扫描（生产
 *   实测 25-32s）。提取缓存按 文件身份+轨道+编解码 keyed，渲染参数
 *   （offset/line/size/source_start）在缓存命中后由服务端重渲染，因此预热
 *   与真实请求的参数差异不影响提取命中；并发的真实请求同样在提取锁上等待。
 *
 * 两项都与 open() 用同一份决策逻辑（defaultSoftSubtitle + 用户显示偏好），
 * 字幕目录本身也进入 30s 客户端单飞缓存。全部 best-effort：任何失败静默
 * （详情页绝不因预热报错），取消只放弃客户端等待——服务端已开始的提取/
 * 匹配会自然完成并留下缓存，属于预期收益；不产生客户端孤儿请求。
 */
object PlaybackResourcePrewarm {

    /** 预热一个「继续播放」目标集的全部重资源。调用方作用域取消即放弃等待。 */
    suspend fun prewarmEpisode(
        services: AniPlayerApi,
        bangumiId: Int,
        episode: Double,
        file: Int,
        languagePref: String?,
        display: SubtitleDisplayPrefs,
        episodeKind: String = "tv",
    ): Unit = withContext(Dispatchers.Default) {
        val danmakuJob = launchQuiet { services.danmaku(bangumiId, episode, file, episodeKind) }
        val subtitleJob = launchQuiet { prewarmDefaultSubtitle(services, bangumiId, episode, file, languagePref, display, episodeKind) }
        danmakuJob.join()
        subtitleJob.join()
    }

    /**
     * 默认软字幕预热：目录（30s 单飞缓存，open() 直接复用）→ 与协调器
     * resolveDefaultSubtitleUrl 相同的纯函数选轨 → 拉取整轨 VTT 字节并丢弃。
     */
    private suspend fun prewarmDefaultSubtitle(
        services: AniPlayerApi,
        bangumiId: Int,
        episode: Double,
        file: Int,
        languagePref: String?,
        display: SubtitleDisplayPrefs,
        episodeKind: String,
    ) {
        val payload = services.subtitles(bangumiId, episode, file, episodeKind)
        val item = defaultSoftSubtitle(payload.subtitles, languagePref) ?: return
        services.subtitleVttBytes(
            services.subtitleVttUrl(
                bangumiId = bangumiId,
                episode = episode,
                file = file,
                episodeKind = episodeKind,
                subtitleId = item.id,
                offset = display.offsetSeconds,
                // 真实地址在 attach 时按转码 source_start 重写；提取缓存不依赖
                // 该参数（服务端缓存后重渲染），预热固定 0 即可。
                sourceStartTime = 0.0,
                line = display.linePercent,
                size = display.sizePercent,
            ),
        )
    }

    private fun CoroutineScope.launchQuiet(block: suspend () -> Unit): Job = launch {
        try {
            block()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Throwable) {
            // 预热失败不影响详情页，也不产生任何 UI 状态。
        }
    }
}
