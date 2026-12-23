package app.aniplayer

import app.aniplayer.ui.screens.BgmComment
import app.aniplayer.ui.screens.BgmCommentContext
import app.aniplayer.ui.screens.BgmEpisodeIdentity
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test

class BgmCommentContextTest {
    private val episodeA = BgmEpisodeIdentity(42, 900, 21.0)
    private val episodeB = BgmEpisodeIdentity(42, 900, 22.0)
    private val reply = BgmComment(id = 7, nickname = "小明", erasable = true)
    private val loaded = BgmCommentContext(episodeA, epId = 123, draft = "还没发出的草稿", replyTo = reply, pendingDelete = reply)

    @Test
    fun sameEpisodePreservesDraftReplyAndDeleteSelection() {
        assertSame(loaded, loaded.forEpisode(episodeA))
    }

    @Test
    fun switchingEpisodeInvalidatesReplyDeleteAndResolvedTarget() {
        val changed = loaded.forEpisode(episodeB)
        assertEquals(0, changed.epId)
        assertNull(changed.replyTo)
        assertNull(changed.pendingDelete)
        assertEquals("", changed.draft)
    }

    @Test
    fun oldRequestCannotResolveTheNewEpisode() {
        val changed = loaded.forEpisode(episodeB)
        assertSame(changed, changed.resolve(loaded.token, 999))
        assertEquals(0, changed.epId)
    }

    @Test
    fun returningToSameEpisodeDoesNotReviveAnOlderRequest() {
        val returned = loaded.forEpisode(episodeB).forEpisode(episodeA)
        assertFalse(returned.accepts(loaded.token))
    }

    @Test
    fun stalePostCompletionDoesNotClearNewEpisodeDraft() {
        val changed = loaded.forEpisode(episodeB).copy(draft = "新集草稿", replyTo = reply)
        assertSame(changed, changed.completePost(loaded.token))
        assertEquals("新集草稿", changed.draft)
    }

    @Test
    fun currentPostCompletionClearsOnlyItsOwnDraftAndReply() {
        val completed = loaded.completePost(loaded.token)
        assertEquals("", completed.draft)
        assertNull(completed.replyTo)
    }

    @Test fun sameEpisodeNumberInAnotherKindInvalidatesCommentActions() {
        val changed = loaded.forEpisode(episodeA.copy(episodeKind = "sp"))
        assertEquals(0, changed.epId)
        assertEquals("", changed.draft)
        assertEquals(null, changed.pendingDelete)
        assertEquals(false, changed.accepts(loaded.token))
    }
}
