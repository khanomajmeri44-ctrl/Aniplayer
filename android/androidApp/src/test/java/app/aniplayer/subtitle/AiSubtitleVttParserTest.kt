package app.aniplayer.subtitle

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class AiSubtitleVttParserTest {
    @Test
    fun parsesDialogueAltSpeakerAndSongRoles() {
        val vtt = """
            WEBVTT

            00:00:01.000 --> 00:00:04.000 line:90% position:50% x-track:dialogue
            这正是我们寻找的星空
            これこそ私たちが探していた星空だ

            00:00:05.000 --> 00:00:08.500 line:6% position:50% x-track:op x-role:song
            <c.ani-op.ani-op-zh>穿越星海奔向黎明</c>
            <i><c.ani-op.ani-op-src>星海を越えて夜明けへ</c></i>

            00:00:10.000 --> 00:00:13.000 line:80% position:50% x-track:dialogue x-speaker:alt
            笨蛋，快看前面！
            バカ、前を見て！
        """.trimIndent()

        val cues = AiSubtitleVttParser.parse(vtt)
        assertEquals(3, cues.size)

        assertEquals(AiSubtitleTrackRole.DIALOGUE, cues[0].track)
        assertEquals(AiSubtitleSpeakerVariant.PRIMARY, cues[0].speaker)
        assertEquals("这正是我们寻找的星空", cues[0].zh)
        assertEquals("これこそ私たちが探していた星空だ", cues[0].src)

        assertEquals(AiSubtitleTrackRole.OP, cues[1].track)
        assertEquals("穿越星海奔向黎明", cues[1].zh)
        assertEquals("星海を越えて夜明けへ", cues[1].src)

        assertEquals(AiSubtitleTrackRole.DIALOGUE, cues[2].track)
        assertEquals(AiSubtitleSpeakerVariant.ALT, cues[2].speaker)
        assertEquals("笨蛋，快看前面！", cues[2].zh)
        assertEquals("バカ、前を見て！", cues[2].src)

        assertEquals(listOf("这正是我们寻找的星空"), AiSubtitleVttParser.activeCues(cues, 2.5).map { it.zh })
        assertEquals(listOf(AiSubtitleTrackRole.OP), AiSubtitleVttParser.activeCues(cues, 6.0).map { it.track })
        assertEquals(emptyList<AiSubtitleCue>(), AiSubtitleVttParser.activeCues(cues, 9.0))
    }

    @Test
    fun handlesSingleLineCueAndLegacyHtmlEntities() {
        val vtt = """
            WEBVTT

            00:01.500 --> 00:03.000
            A &amp; B &lt;3&gt;
        """.trimIndent()

        val cues = AiSubtitleVttParser.parse(vtt)
        assertEquals(1, cues.size)
        assertEquals("A & B <3>", cues[0].zh)
        assertNull(cues[0].src)
    }
}
