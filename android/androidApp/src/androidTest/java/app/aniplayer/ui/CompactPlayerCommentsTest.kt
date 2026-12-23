package app.aniplayer.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import app.aniplayer.ui.screens.BgmComment
import app.aniplayer.ui.screens.BgmSegment
import app.aniplayer.ui.screens.CommentComposer
import app.aniplayer.ui.screens.CommentItem
import app.aniplayer.ui.screens.ModernQuickSettingsSheet
import app.aniplayer.ui.theme.AniPlayerTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

/** Component tests use local data and callbacks; no external Bangumi write or playback request. */
class CompactPlayerCommentsTest {
    @get:Rule val compose = createComposeRule()

    private val other = BgmComment(id = 7, nickname = "别人的昵称", date = "今天", segments = listOf(BgmSegment.Text("完整正文")))
    private val own = other.copy(id = 8, nickname = "自己的昵称", erasable = true)

    @Test
    fun replyTargetsTheSelectedCommentAndOnlyOwnCommentCanBeDeleted() {
        var replied: BgmComment? = null
        var deleted: BgmComment? = null
        compose.setContent {
            AniPlayerTheme {
                Column {
                    CommentItem(other, {}, { replied = it }, { deleted = it })
                    CommentItem(own, {}, { replied = it }, { deleted = it })
                }
            }
        }
        compose.onAllNodesWithText("回复")[0].performClick()
        assertSame(other, replied)
        compose.onNodeWithText("删除").performClick()
        assertSame(own, deleted)
    }

    @Test
    fun readOnlyCommentsKeepContentWhileMutationActionsAreDisabled() {
        compose.setContent { AniPlayerTheme { CommentItem(own, {}, {}, {}, canReply = false) } }
        compose.onNodeWithText("完整正文").assertExists()
        compose.onNodeWithText("回复").assertIsNotEnabled()
        compose.onNodeWithText("删除").assertIsNotEnabled()
    }

    @Test
    fun narrowLargeFontCommentsWrapNicknameBodyAndQuoteWithoutTruncating() {
        val nickname = "长昵称也应该自然换行保持回复和删除可达".repeat(2)
        val body = "这是一段很长的评论正文，保留全部内容并且跟随系统字体放大。".repeat(3)
        val quote = "被引用的评论也应该保留全文和自然换行。".repeat(3)
        var replied = false
        compose.setContent {
            val density = LocalDensity.current
            CompositionLocalProvider(LocalDensity provides Density(density.density, 1.5f)) {
                AniPlayerTheme {
                    Column(Modifier.width(280.dp).verticalScroll(rememberScrollState())) {
                        CommentItem(own.copy(nickname = nickname, segments = listOf(BgmSegment.Quote(quote), BgmSegment.Text(body))), {}, { replied = true }, {})
                    }
                }
            }
        }
        for (text in listOf(nickname, body, quote)) {
            val results = mutableListOf<TextLayoutResult>()
            val action = compose.onNodeWithText(text).fetchSemanticsNode().config[SemanticsActions.GetTextLayoutResult].action
            assertTrue(action?.invoke(results) == true)
            assertTrue(results.single().lineCount > 1)
            assertTrue("content must wrap rather than truncate", !results.single().hasVisualOverflow)
        }
        compose.onNodeWithText("回复").performClick()
        assertTrue(replied)
    }

    @Test
    fun composerGrowsForMultilineDraftAndShrinksAfterClearing() {
        compose.setContent {
            var draft by remember { mutableStateOf("") }
            AniPlayerTheme { CommentComposer(draft, { draft = it }, null, {}, false, "", {}) }
        }
        val field = compose.onNode(hasSetTextAction())
        val emptyHeight = field.fetchSemanticsNode().boundsInRoot.height
        field.performTextReplacement("第一行\n第二行\n第三行")
        compose.waitForIdle()
        assertTrue(field.fetchSemanticsNode().boundsInRoot.height > emptyHeight)
        field.performTextReplacement("")
        compose.waitForIdle()
        assertEquals(emptyHeight, field.fetchSemanticsNode().boundsInRoot.height, 1f)
    }

    @Test
    fun cancellingReplyKeepsTheDraftAndSendUsesCurrentComposerAction() {
        var sends = 0
        compose.setContent {
            var reply by remember { mutableStateOf<BgmComment?>(other) }
            AniPlayerTheme { CommentComposer("我的草稿", {}, reply, { reply = null }, false, "", { sends++ }) }
        }
        compose.onNodeWithText("取消回复").performClick()
        compose.onNodeWithText("回复 别人的昵称").assertDoesNotExist()
        compose.onNodeWithText("我的草稿").assertExists()
        compose.onNode(androidx.compose.ui.test.hasContentDescription("发表本集吐槽")).performClick()
        assertEquals(1, sends)
    }

    @Test
    fun playbackSettingsKeepSubtitleSpeedQualityAndOpenDanmaku() {
        var danmakuOpened = false
        compose.setContent {
            AniPlayerTheme {
                androidx.compose.material3.Surface(color = androidx.compose.ui.graphics.Color(0xff161a20)) {
                ModernQuickSettingsSheet(null, null, null, null, 0f, 90f, 100f, {}, {}, {}, {}, { _, _, _ -> }, {}, { _, _ -> }, onOpenDanmaku = { danmakuOpened = true })
                }
            }
        }
        compose.onNodeWithText("画面分辨率").assertExists()
        compose.onNodeWithText("播放倍速").performClick()
        compose.onNodeWithText("选择播放速率").assertExists()
        compose.onNodeWithText("字幕管理").performClick()
        compose.onNodeWithText("关闭字幕").assertExists()
        compose.onNodeWithText("弹幕设置").performClick()
        assertTrue(danmakuOpened)
    }
}
