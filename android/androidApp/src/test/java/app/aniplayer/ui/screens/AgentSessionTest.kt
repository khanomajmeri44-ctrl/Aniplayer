package app.aniplayer.ui.screens

import app.aniplayer.shared.model.AgentRun
import org.junit.Assert.*
import org.junit.Test

class AgentSessionTest {
    @Test fun pollingPauseRetainsRunAndRejectsStaleCallbacks() {
        val state = AgentUiState()
        try {
            state.runId = "current"
            state.run = AgentRun(id = state.runId, status = "planning")
            assertTrue(state.pollFailed("previous", 5))
            for (miss in 1..4) assertFalse(state.pollFailed("current", miss))
            assertTrue(state.busy)
            assertTrue(state.pollFailed("current", 5))
            assertFalse(state.busy)
            assertTrue(state.error.isNotBlank())
            state.paused = false
            assertTrue(state.busy)
            state.run = state.run?.copy(status = "completed")
            assertTrue(state.pollFailed("current", 6))
            assertFalse(state.paused)
        } finally { state.close() }
    }

    @Test fun switchingThreadsDropsImagesAndInvalidatesPicker() {
        val state = AgentUiState()
        try {
            state.draft = "draft"
            state.attachedImages.add("image")
            val generation = state.generation
            state.clearConversation()
            assertTrue(state.attachedImages.isEmpty())
            assertTrue(state.draft.isEmpty())
            assertNotEquals(generation, state.generation)
        } finally { state.close() }
    }
}
