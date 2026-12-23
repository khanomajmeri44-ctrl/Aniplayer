package app.aniplayer.ui.playback

import androidx.compose.runtime.mutableStateOf
import app.aniplayer.shared.model.*
import kotlinx.coroutines.*
import org.junit.Test
import org.junit.Assert.*

/** Android adapter semantics; independent of network/device startup acceptance. */
class PlayerDanmakuPreferencesTest {
    @Test fun earlyEnableEditDoesNotClobberSavedFontAndLateHydrationCannotUndoEdit() {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        val writes = mutableListOf<PreferencesPatch>()
        val holder = PlayerDanmakuPreferences(scope, { writes += it }, mutableStateOf(true))
        holder.toggle()
        assertEquals(false, writes.single().danmakuEnabled)
        assertNull(writes.single().danmakuSettings)
        holder.hydrate(PreferencesPayload(preferences = Preferences(danmakuEnabled = true, danmakuSettings = DanmakuSettings(fontId = "saved"))))
        assertFalse(holder.enabled); assertEquals("saved", holder.settings.fontId)
        scope.cancel()
    }
    @Test fun settingsEditKeepsSavedDisabledStateAndPersistsLatestExplicitFields() {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        val writes = mutableListOf<PreferencesPatch>()
        val holder = PlayerDanmakuPreferences(scope, { writes += it }, mutableStateOf(true))
        holder.updateSettings(DanmakuSettings(fontId = "manual"))
        assertNull(writes.single().danmakuEnabled)
        holder.hydrate(PreferencesPayload(preferences = Preferences(danmakuEnabled = false, danmakuSettings = DanmakuSettings(fontId = "old"))))
        assertFalse(holder.enabled); assertEquals("manual", holder.settings.fontId)
        holder.toggle()
        assertEquals(true, writes.last().danmakuEnabled); assertEquals("manual", writes.last().danmakuSettings?.fontId)
        scope.cancel()
    }
    @Test fun newestEditCancelsObsoletePendingPersistence() {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        var cancelled = 0
        val holder = PlayerDanmakuPreferences(scope, { try { awaitCancellation() } finally { cancelled++ } }, mutableStateOf(true))
        holder.toggle(); holder.updateSettings(DanmakuSettings(opacity = 0.2)); assertEquals(1, cancelled)
        scope.cancel(); assertEquals(2, cancelled)
    }
}
