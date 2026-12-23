package app.aniplayer.shared.playback

import app.aniplayer.shared.model.SubtitleItem

private val RE_SIMPLIFIED = Regex("(简体|简中|简日|simplified|zh-cn|zh-hans|\\bchs\\b|\\bjpsc\\b)", RegexOption.IGNORE_CASE)
private val RE_CHINESE = Regex("(中文|chinese|\\bzho\\b|\\bchi\\b|\\bzh\\b)", RegexOption.IGNORE_CASE)
private val RE_TRADITIONAL = Regex("(繁体|繁中|繁日|traditional|zh-tw|zh-hant|\\bcht\\b|\\bjptc\\b)", RegexOption.IGNORE_CASE)
private val RE_SUPPLEMENTAL = Regex("(annotation|commentary|comments?|signs?\\s*(&|and|\\+)?\\s*songs?|歌词|注释|註釋|评论|評論|解说|解說)", RegexOption.IGNORE_CASE)

/** 图像字幕（PGS/VOB/DVB 位图）：无法转 VTT，只能转码烧录。 */
private val IMAGE_SUBTITLE_FORMATS = setOf("pgs", "vobsub", "vob_subtitle", "dvbsub", "dvb_subtitle", "dvdsub", "hdmv_pgs_subtitle", "hdmv_text_subtitle", "dvb_teletext")

/** 文本字幕格式：服务端 /api/subtitles/vtt 可直接转出（含内嵌/外挂 ASS、SSA）。 */
private val TEXT_SUBTITLE_FORMATS = setOf("srt", "vtt", "webvtt", "ass", "ssa", "sub", "smi", "lrc", "txt")

/** 语言分级：简中 0 → 泛中文 1 → 繁中 2 → 其他 3（与网页端 subtitleMode.ts 对齐）。 */
fun subtitleLanguageRank(item: SubtitleItem): Int {
    val text = "${item.language.orEmpty()} ${item.languageCode.orEmpty()} ${item.name.orEmpty()}".lowercase()
    if (RE_SIMPLIFIED.containsMatchIn(text)) return 0
    if (RE_CHINESE.containsMatchIn(text) && !RE_TRADITIONAL.containsMatchIn(text)) return 1
    if (RE_TRADITIONAL.containsMatchIn(text)) return 2
    return 3
}

/** 语言偏好键：中系用 zh-级 别（同语系不细分），其他语言用 language_code/language 小写。 */
fun subtitleLanguageKey(item: SubtitleItem): String {
    val rank = subtitleLanguageRank(item)
    if (rank < 3) return "zh-$rank"
    return (item.languageCode ?: item.language ?: "unknown").trim().lowercase().ifEmpty { "unknown" }
}

/** 注释/歌词/评论音轨等补充字幕：同语言的主字幕存在时不应作为默认。 */
fun isSupplementalSubtitle(item: SubtitleItem): Boolean {
    val text = "${item.name.orEmpty()} ${item.language.orEmpty()}".lowercase()
    return RE_SUPPLEMENTAL.containsMatchIn(text)
}

/**
 * 该字幕能否经服务端转成 VTT 软字幕：文本格式（含内嵌 ASS——服务端
 * embedded_subtitle_vtt 会把定位/字号烘进 cue settings）可以；图像字幕只能烧录。
 * format 字段：外挂文件=扩展名，内封轨=编解码器名。
 */
fun isVttConvertibleSubtitle(item: SubtitleItem): Boolean {
    val format = (item.format ?: "").trim().lowercase()
    if (format.isEmpty()) {
        // 未知格式：非 burn（服务端已按可解码文本标记为 track）按可转处理。
        return item.renderMode != "burn"
    }
    return format in TEXT_SUBTITLE_FORMATS
}

/** 归一化候选：可用；补充轨（歌词/注释等）在同语言主字幕存在时剔除；同名去重。 */
fun normalizeSubtitleCandidates(items: List<SubtitleItem>): List<SubtitleItem> {
    val valid = items.filter { it.id.isNotBlank() && it.usable }
    val primaryLanguages = valid.filter { !isSupplementalSubtitle(it) }
        .map { subtitleLanguageKey(it) }
        .toSet()
    val seen = HashSet<String>()
    return valid.filter { item ->
        if (isSupplementalSubtitle(item) && subtitleLanguageKey(item) in primaryLanguages) return@filter false
        val name = item.name.orEmpty().lowercase()
            .replace(Regex("\\.[a-z0-9]{2,5}$"), "")
            .replace(Regex("[^\\p{L}\\p{N}]+"), " ").trim()
        seen.add("${item.id.lowercase()}|$name")
    }
}

/**
 * 默认字幕：简中 → 泛中文 → 繁中 → 其他语言里最靠前的一个；没有可用字幕返回
 * null（=不显示）。与网页端 preferredSubtitle 语义对齐。
 */
fun preferredSubtitle(items: List<SubtitleItem>): SubtitleItem? =
    normalizeSubtitleCandidates(items)
        .mapIndexed { index, item -> Triple(item, subtitleLanguageRank(item), index) }
        .sortedWith(compareBy({ it.second }, { it.third }))
        .firstOrNull()?.first

/** 按语言偏好键匹配（用于恢复用户上次手动选择的字幕语言）。 */
fun matchSubtitleByKey(items: List<SubtitleItem>, key: String): SubtitleItem? =
    normalizeSubtitleCandidates(items).firstOrNull { subtitleLanguageKey(it) == key }

/** 手动选择要持久化的键：字幕自己的语言键；关闭字幕存 OFF。 */
fun subtitlePrefValue(item: SubtitleItem?): String =
    item?.let { subtitleLanguageKey(it) } ?: SUBTITLE_PREF_OFF

const val SUBTITLE_PREF_OFF = "off"

/**
 * 默认字幕解析的纯决策部分：给定字幕列表与用户语言偏好键（null=从未手动设置），
 * 返回应作为默认的软字幕条目；OFF/无合适候选返回 null。
 *
 * 候选只考虑可转 VTT 的文本轨（含内嵌 ASS）：默认链不再放弃“仅有内封 ASS”的
 * 文件（Re:Zero S04 即此类）；图像字幕保留给手动选择的烧录路径。
 */
fun defaultSoftSubtitle(items: List<SubtitleItem>, languagePref: String?): SubtitleItem? {
    if (languagePref == SUBTITLE_PREF_OFF) return null
    val candidates = normalizeSubtitleCandidates(items).filter { isVttConvertibleSubtitle(it) }
    if (candidates.isEmpty()) return null
    if (languagePref != null) {
        matchSubtitleByKey(candidates, languagePref)?.let { return it }
    }
    return preferredSubtitle(candidates)
}
