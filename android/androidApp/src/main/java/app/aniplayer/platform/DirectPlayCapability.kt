package app.aniplayer.platform

import android.media.MediaCodecList
import android.media.MediaFormat
import app.aniplayer.shared.model.VideoFile

/**
 * 设备直通能力判定：服务端 compatibility_required 按浏览器兼容给出（HEVC/10bit
 * 一律要求转码），但安卓设备普遍具备 HEVC 硬解。这里按「视频编码+音频编码」查询
 * MediaCodecList；判定通过时播放协调器无视兼容标记直放原片（原画+零转码等待）。
 *
 * 10bit（HEVC Main 10）：按 profileLevels 严格判定（profile 2）——ExoPlayer
 * 的轨道选择以同一份 MediaCodecList 为准：列表没有 profile 2 时直放必然在
 * 解码初始化即失败（模拟器 goldfish/软解均如此，实测确认）。乐观尝试只会白付
 * 一次「失败+重开」（冷进程首开 ~7s），严格判定则零代价走转码。真机 HEVC
 * Main 10 硬解普遍在列（2016 后 SoC 标配），直放立即生效。协调器仍保留
 * 失败自动回退与进程内记忆（markDirectPlayFailed）作为兜底。
 */
object DirectPlayCapability {

    /** AOSP 平台解码器齐全、可直接播放的音频编码。 */
    private val SAFE_AUDIO_CODECS = setOf("aac", "mp3", "flac", "opus", "vorbis", "pcm_s16le")

    @Volatile
    private var cache: MutableMap<String, Boolean> = HashMap()

    /** 解码失败的 (mime, 10bit) 组合：进程内不再直通，直接走转码。 */
    @Volatile
    private var failedKeys: MutableSet<String> = HashSet()

    fun canDirectPlay(file: VideoFile): Boolean {
        val videoCodec = file.codecName.trim().lowercase()
        val audioCodec = file.audioCodec.trim().lowercase()
        if (audioCodec.isNotEmpty() && audioCodec !in SAFE_AUDIO_CODECS) return false
        val mime = when (videoCodec) {
            "hevc", "h265" -> MediaFormat.MIMETYPE_VIDEO_HEVC
            "h264", "avc", "avc1" -> MediaFormat.MIMETYPE_VIDEO_AVC
            "vp9" -> MediaFormat.MIMETYPE_VIDEO_VP9
            "av1" -> MediaFormat.MIMETYPE_VIDEO_AV1
            else -> return false
        }
        val tenBit = file.pixelFormat.contains("10le") || file.pixelFormat.contains("10be") ||
            file.pixelFormat.contains("p10")
        // H.264 10bit（Hi10P）几乎无实现；HEVC 10bit（Main 10）按 profileLevels 严格判定。
        val key = "$mime:$tenBit"
        synchronized(failedKeys) { if (key in failedKeys) return false }
        cache[key]?.let { return it }
        val result = runCatching { probeDecoder(mime, file, tenBit) }.getOrDefault(false)
        cache[key] = result
        return result
    }

    /** 直放实际解码失败（协调器回退转码时上报）：进程内记忆，避免反复失败重试。 */
    fun markDirectPlayFailed(file: VideoFile) {
        val videoCodec = file.codecName.trim().lowercase()
        val mime = when (videoCodec) {
            "hevc", "h265" -> MediaFormat.MIMETYPE_VIDEO_HEVC
            "h264", "avc", "avc1" -> MediaFormat.MIMETYPE_VIDEO_AVC
            "vp9" -> MediaFormat.MIMETYPE_VIDEO_VP9
            "av1" -> MediaFormat.MIMETYPE_VIDEO_AV1
            else -> return
        }
        val tenBit = file.pixelFormat.contains("10le") || file.pixelFormat.contains("10be") ||
            file.pixelFormat.contains("p10")
        synchronized(failedKeys) { failedKeys.add("$mime:$tenBit") }
    }

    /**
     * 该 mime 在本机存在解码器（按 1080p 探测）；HEVC 10bit 额外要求解码器
     * 声明 profile 2（Main 10）——与 ExoPlayer 轨道选择的判定源一致。
     */
    private fun probeDecoder(mime: String, file: VideoFile, tenBit: Boolean): Boolean {
        if (mime == MediaFormat.MIMETYPE_VIDEO_AVC && tenBit) return false
        val width = (file.width ?: 1920).coerceAtLeast(640)
        val height = (file.height ?: 1080).coerceAtLeast(360)
        val format = MediaFormat.createVideoFormat(mime, width, height)
        val list = MediaCodecList(MediaCodecList.REGULAR_CODECS)
        val decoder = list.findDecoderForFormat(format) ?: return false
        if (mime == MediaFormat.MIMETYPE_VIDEO_HEVC && tenBit) {
            val codecInfo = list.codecInfos.firstOrNull { it.name == decoder } ?: return false
            val capabilities = runCatching { codecInfo.getCapabilitiesForType(mime) }.getOrNull() ?: return false
            return capabilities.profileLevels.any { it.profile == 2 }
        }
        return true
    }
}
