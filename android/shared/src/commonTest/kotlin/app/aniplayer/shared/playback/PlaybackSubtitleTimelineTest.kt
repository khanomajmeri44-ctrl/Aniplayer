package app.aniplayer.shared.playback

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class PlaybackSubtitleTimelineTest {
    @Test fun externalSamePathIsUntouched() {
        val external = "https://external.example/api/subtitles/vtt?source_start=0"
        assertEquals(external, subtitleUrlForSource(external, 600.0))
    }
    @Test fun absoluteVttMustMatchTheTrustedEndpoint() {
        val url = "https://production.test/api/subtitles/vtt?source_start=0"
        assertTrue(subtitleUrlForSource(url, 600.0, "https://production.test/api/subtitles/vtt").contains("source_start=600.000"))
        assertEquals(url, subtitleUrlForSource(url, 600.0, "https://another.test/api/subtitles/vtt"))
    }
    @Test fun relativeVttPreservesEncodedSubtitleDisplayParametersAndFragment() {
        val result = subtitleUrlForSource("/api/subtitles/vtt?subtitle=a%26b&offset=-1.5&source_start=0&line=82&size=110#cue", 600.125)
        assertTrue(result.contains("subtitle=a%26b&offset=-1.5"))
        assertTrue(result.contains("source_start=600.125"))
        assertTrue(result.endsWith("#cue"))
        assertEquals(1, Regex("source_start=").findAll(result).count())
    }
}
