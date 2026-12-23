package app.aniplayer.ui.playback

import app.aniplayer.shared.model.AcousticEpisodePayload
import app.aniplayer.shared.model.AcousticSegment
import app.aniplayer.shared.model.AcousticSongInfo
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SongRecognitionOverlayTest {
    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun `activeAcousticSegment matches only inside segment bounds`() {
        val segs = listOf(
            AcousticSegment(
                kind = "op",
                start = 60.0,
                end = 150.0,
                song = AcousticSongInfo(
                    songId = 28151022L,
                    title = "鳥の詩",
                    artists = "Lia",
                    neteaseUrl = "https://music.163.com/#/song?id=28151022",
                ),
            ),
        )
        assertNull(activeAcousticSegment(segs, 10.0))
        assertEquals("鳥の詩", activeAcousticSegment(segs, 90.0)?.song?.title)
        assertNull(activeAcousticSegment(segs, 160.0))
        assertEquals("OP", acousticKindLabel("op"))
        assertEquals("ED", acousticKindLabel("ed"))
        assertEquals("插入曲", acousticKindLabel("lyric"))
        assertEquals(6_000L, SONG_BADGE_AUTO_DISMISS_MS)
    }

    @Test
    fun `deserializes AcousticEpisodePayload cleanly`() {
        val raw = """
            {
              "ok": true,
              "enabled": true,
              "song_recognize_enabled": true,
              "state": "ready",
              "segments": [
                {
                  "kind": "ed",
                  "start": 1260.0,
                  "end": 1350.0,
                  "confidence": 0.94,
                  "source": "cross_episode",
                  "song": {
                    "song_id": 29550256,
                    "title": "エレメンタリオで会いましょう!",
                    "artists": "BRILLIANT4",
                    "album": "",
                    "cover_url": "",
                    "netease_url": "https://music.163.com/#/song?id=29550256"
                  }
                }
              ]
            }
        """.trimIndent()
        val parsed = json.decodeFromString(AcousticEpisodePayload.serializer(), raw)
        assertEquals("ready", parsed.state)
        assertEquals(1, parsed.segments.size)
        assertEquals("ed", parsed.segments[0].kind)
        assertEquals(29550256L, parsed.segments[0].song.songId)
        assertEquals("https://music.163.com/#/song?id=29550256", parsed.segments[0].song.neteaseUrl)
    }
}
