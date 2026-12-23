package app.aniplayer.subtitle

enum class AiSubtitleTrackRole {
    DIALOGUE,
    OP,
    ED,
    LYRIC,
    AMBIENT,
}

enum class AiSubtitleSpeakerVariant {
    PRIMARY,
    ALT,
    ALT2,
    AMBIENT,
}

data class AiSubtitleCue(
    val id: String,
    val startSec: Double,
    val endSec: Double,
    val track: AiSubtitleTrackRole,
    val speaker: AiSubtitleSpeakerVariant,
    val zh: String,
    val src: String? = null,
)

object AiSubtitleVttParser {
    private val TIMING_RE = Regex(
        """^((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s+-->\s+((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})([^\r\n]*)$"""
    )
    private val TRACK_RE = Regex("""(?:^|\s)x-track:(op|ed|lyric|dialogue|ambient)\b""", RegexOption.IGNORE_CASE)
    private val SPEAKER_RE = Regex("""(?:^|\s)x-speaker:(primary|alt|alt2|ambient)\b""", RegexOption.IGNORE_CASE)
    private val ROLE_SONG_RE = Regex("""(?:^|\s)x-role:song\b""", RegexOption.IGNORE_CASE)
    private val TAG_RE = Regex("""</?(?:c(?:\.[^>\s]+)*|i|b|u|v(?:\s+[^>]*)?|lang(?:\s+[^>]*)?|ruby|rt)>""", RegexOption.IGNORE_CASE)
    private val CLASS_ZH_RE = Regex("""<c\.[^>\s]*-zh\b""", RegexOption.IGNORE_CASE)
    private val CLASS_SRC_RE = Regex("""<c\.[^>\s]*-src\b""", RegexOption.IGNORE_CASE)
    private val CLASS_OP_RE = Regex("""<c\.ani-op\b""", RegexOption.IGNORE_CASE)
    private val CLASS_ED_RE = Regex("""<c\.ani-ed\b""", RegexOption.IGNORE_CASE)
    private val CLASS_LYRIC_RE = Regex("""<c\.ani-lyric\b""", RegexOption.IGNORE_CASE)

    fun parse(vttText: String): List<AiSubtitleCue> {
        val normalized = vttText.removePrefix("\uFEFF").replace("\r\n", "\n").replace('\r', '\n')
        val blocks = normalized.split(Regex("""\n\s*\n"""))
        val cues = mutableListOf<AiSubtitleCue>()
        var seq = 0

        for (block in blocks) {
            val lines = block.split('\n').map { it.trimEnd() }
            var timingIdx = -1
            var match: MatchResult? = null
            for (i in lines.indices) {
                val m = TIMING_RE.matchEntire(lines[i].trim())
                if (m != null) {
                    timingIdx = i
                    match = m
                    break
                }
            }
            if (match == null || timingIdx < 0) continue
            val start = parseTimestamp(match.groupValues[1]) ?: continue
            val end = parseTimestamp(match.groupValues[2]) ?: continue
            if (end <= start) continue

            val settings = match.groupValues[3].trim()
            val bodyLines = lines.drop(timingIdx + 1).filter { it.isNotBlank() }
            if (bodyLines.isEmpty()) continue

            val joinedBody = bodyLines.joinToString("\n")
            val track = detectTrack(settings, joinedBody)
            val speaker = detectSpeaker(settings, track)

            val zhLines = mutableListOf<String>()
            val srcLines = mutableListOf<String>()
            var hasExplicitRoleClasses = false
            for (rawLine in bodyLines) {
                val clean = stripTags(rawLine)
                if (clean.isEmpty()) continue
                when {
                    CLASS_ZH_RE.containsMatchIn(rawLine) -> {
                        hasExplicitRoleClasses = true
                        zhLines.add(clean)
                    }
                    CLASS_SRC_RE.containsMatchIn(rawLine) -> {
                        hasExplicitRoleClasses = true
                        srcLines.add(clean)
                    }
                    else -> zhLines.add(clean)
                }
            }

            val zh: String
            val src: String?
            if (hasExplicitRoleClasses) {
                zh = (zhLines.ifEmpty { srcLines }).joinToString("\n")
                src = if (zhLines.isNotEmpty() && srcLines.isNotEmpty()) srcLines.joinToString("\n") else null
            } else if (zhLines.size >= 2) {
                zh = zhLines[0]
                src = zhLines.drop(1).joinToString("\n")
            } else {
                zh = zhLines.firstOrNull().orEmpty()
                src = null
            }
            if (zh.isEmpty()) continue

            seq += 1
            cues.add(
                AiSubtitleCue(
                    id = "ai-cue-$seq",
                    startSec = start,
                    endSec = end,
                    track = track,
                    speaker = speaker,
                    zh = zh,
                    src = src,
                ),
            )
        }
        return cues
    }

    fun activeCues(cues: List<AiSubtitleCue>, currentSec: Double): List<AiSubtitleCue> {
        if (!currentSec.isFinite() || cues.isEmpty()) return emptyList()
        return cues.filter { currentSec >= it.startSec && currentSec < it.endSec }
    }

    private fun parseTimestamp(raw: String): Double? {
        val parts = raw.trim().replace(',', '.').split(':')
        if (parts.size !in 2..3) return null
        val nums = parts.map { it.toDoubleOrNull() ?: return null }
        if (nums.any { !it.isFinite() || it < 0.0 }) return null
        return if (nums.size == 3) nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]
        else nums[0] * 60.0 + nums[1]
    }

    private fun detectTrack(settings: String, body: String): AiSubtitleTrackRole {
        val fromSetting = TRACK_RE.find(settings)?.groupValues?.getOrNull(1)?.lowercase()
        return when (fromSetting) {
            "op" -> AiSubtitleTrackRole.OP
            "ed" -> AiSubtitleTrackRole.ED
            "lyric" -> AiSubtitleTrackRole.LYRIC
            "ambient" -> AiSubtitleTrackRole.AMBIENT
            "dialogue" -> AiSubtitleTrackRole.DIALOGUE
            else -> when {
                CLASS_OP_RE.containsMatchIn(body) -> AiSubtitleTrackRole.OP
                CLASS_ED_RE.containsMatchIn(body) -> AiSubtitleTrackRole.ED
                CLASS_LYRIC_RE.containsMatchIn(body) -> AiSubtitleTrackRole.LYRIC
                ROLE_SONG_RE.containsMatchIn(settings) -> AiSubtitleTrackRole.OP
                else -> AiSubtitleTrackRole.DIALOGUE
            }
        }
    }

    private fun detectSpeaker(settings: String, track: AiSubtitleTrackRole): AiSubtitleSpeakerVariant {
        if (track == AiSubtitleTrackRole.AMBIENT) return AiSubtitleSpeakerVariant.AMBIENT
        return when (SPEAKER_RE.find(settings)?.groupValues?.getOrNull(1)?.lowercase()) {
            "alt" -> AiSubtitleSpeakerVariant.ALT
            "alt2" -> AiSubtitleSpeakerVariant.ALT2
            "ambient" -> AiSubtitleSpeakerVariant.AMBIENT
            else -> AiSubtitleSpeakerVariant.PRIMARY
        }
    }

    private fun stripTags(line: String): String =
        TAG_RE.replace(line, "")
            .replace("&amp;", "&")
            .replace("&lt;", "<")
            .replace("&gt;", ">")
            .replace("&quot;", "\"")
            .replace("&#39;", "'")
            .replace("&nbsp;", " ")
            .trim()
}
