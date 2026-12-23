package app.aniplayer

import app.aniplayer.ui.screens.agentListNearBottom
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AgentAutoScrollTest {
    @Test
    fun `empty or not yet laid out list follows to bottom`() {
        assertTrue(agentListNearBottom(totalItemsCount = 0, lastVisibleIndex = -1))
        // 列表已被新会话替换但尚未测量：没有可见项时仍应定位到最新。
        assertTrue(agentListNearBottom(totalItemsCount = 40, lastVisibleIndex = -1))
    }

    @Test
    fun `list at bottom follows new messages`() {
        assertTrue(agentListNearBottom(totalItemsCount = 10, lastVisibleIndex = 9))
        assertTrue(agentListNearBottom(totalItemsCount = 10, lastVisibleIndex = 8))
    }

    @Test
    fun `user reading history is not yanked down`() {
        assertFalse(agentListNearBottom(totalItemsCount = 10, lastVisibleIndex = 7))
        assertFalse(agentListNearBottom(totalItemsCount = 10, lastVisibleIndex = 0))
    }

    @Test
    fun `single item list is always at bottom`() {
        assertTrue(agentListNearBottom(totalItemsCount = 1, lastVisibleIndex = 0))
    }
}
