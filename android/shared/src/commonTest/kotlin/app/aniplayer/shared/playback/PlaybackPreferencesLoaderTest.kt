package app.aniplayer.shared.playback

import app.aniplayer.shared.model.*
import kotlinx.coroutines.*
import kotlinx.coroutines.test.*
import kotlin.test.*

@OptIn(ExperimentalCoroutinesApi::class)
class PlaybackPreferencesLoaderTest {
    @Test fun cachedSettingsAndFontsAppearWhileFreshPreferencesWait() = runTest {
        val gate = CompletableDeferred<Unit>()
        val cached = PreferencesPayload(preferences = Preferences(danmakuEnabled = false))
        val loader = PlaybackPreferencesLoader(backgroundScope,
            hydrate = { onCached -> onCached(cached); gate.await(); PreferencesPayload() },
            fonts = { listOf(DanmakuFontEntry(id = "font")) },
        )
        loader.start(); runCurrent()
        val resources = loader.state.value
        gate.complete(Unit); runCurrent(); loader.close()
        assertEquals(false, resources.preferences?.preferences?.danmakuEnabled)
        assertEquals("font", resources.fonts.singleOrNull()?.id)
    }
    @Test fun failedPreferencesDoNotPreventFontCatalogAndCloseCancelsBoth() = runTest {
        val loader = PlaybackPreferencesLoader(backgroundScope,
            hydrate = { error("preferences unavailable") }, fonts = { listOf(DanmakuFontEntry(id = "font")) },
        )
        loader.start(); runCurrent(); assertEquals(1, loader.state.value.fonts.size); loader.close()
        var cancelled = 0
        val waiting = PlaybackPreferencesLoader(backgroundScope,
            hydrate = { try { awaitCancellation() } finally { cancelled++ } },
            fonts = { try { awaitCancellation() } finally { cancelled++ } },
        )
        waiting.start(); runCurrent(); waiting.close(); runCurrent(); assertEquals(2, cancelled)
    }
}
