package app.aniplayer.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.material3.Text
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTouchInput
import app.aniplayer.shared.model.PlaybackRequest
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.playback.PlaybackViewState
import app.aniplayer.ui.playback.rememberPlaybackTimeline
import app.aniplayer.ui.playback.rememberPlayerScreenState
import app.aniplayer.ui.screens.PlayerTimelineControls
import app.aniplayer.ui.theme.AniPlayerTheme
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import java.util.concurrent.atomic.AtomicInteger

class PlayerTimelineRenderingTest {
    @get:Rule val compose = createComposeRule()
    private val ready = PlaybackViewState.Ready(
        PlaybackRequest(42, 3.0, 0, "Example"),
        PlaybackSource("https://example.test/video.mp4", 0.0, 120.0, false),
        positionSeconds = 30.0,
        durationSeconds = 120.0,
        bufferedSeconds = 60.0,
        playing = true,
        buffering = false,
        volume = 1f,
        muted = false,
    )

    @Composable
    private fun ScreenObserver(state: MutableStateFlow<PlaybackViewState>, count: AtomicInteger) {
        val snapshot by rememberPlayerScreenState(state)
        Text((snapshot as? PlaybackViewState.Ready)?.request?.title ?: "Loading")
        SideEffect { count.incrementAndGet() }
    }

    @Composable
    private fun TimelineObserver(state: MutableStateFlow<PlaybackViewState>) {
        val timeline by rememberPlaybackTimeline(state)
        Text("progress=${timeline?.positionSeconds},buffer=${timeline?.bufferedSeconds}")
    }

    @Test
    fun timelineAdvancesWithoutRecomposingScreenConsumer() {
        val state = MutableStateFlow<PlaybackViewState>(ready)
        val screenCompositions = AtomicInteger()
        compose.setContent { Column { ScreenObserver(state, screenCompositions); TimelineObserver(state) } }
        compose.waitForIdle()
        val before = screenCompositions.get()
        repeat(20) { sample ->
            compose.runOnIdle { state.value = ready.copy(positionSeconds = 30.25 + sample / 4.0, bufferedSeconds = 61.0 + sample) }
            compose.waitForIdle()
        }
        compose.onNodeWithText("progress=35.0,buffer=80.0").assertExists()
        assertEquals("screen must ignore position and buffering samples", before, screenCompositions.get())
        compose.runOnIdle { state.value = ready.copy(playing = false) }
        compose.waitForIdle()
        assertTrue("pause must reach screen", screenCompositions.get() > before)
    }

    @Test
    fun scrubbingOnlyNotifiesRootAtStartAndFinishAndCommitsLatestTarget() {
        val state = MutableStateFlow<PlaybackViewState>(ready)
        val rootCompositions = AtomicInteger()
        val seeks = mutableListOf<Double>()
        var interactions = 0
        compose.setContent {
            var scrubbing by remember { mutableStateOf(false) }
            var tick by remember { mutableIntStateOf(0) }
            AniPlayerTheme {
                Column {
                    Text("root=$scrubbing:$tick")
                    SideEffect { rootCompositions.incrementAndGet() }
                    PlayerTimelineControls(
                        playbackState = state,
                        compact = true,
                        enabled = true,
                        onSeek = { seeks += it },
                        onUserInteraction = { interactions++; tick++ },
                        onScrubbingChanged = { scrubbing = it },
                        modifier = Modifier.testTag("timeline"),
                    )
                }
            }
        }
        val timeline = compose.onNodeWithTag("timeline")
        timeline.performTouchInput { down(Offset(width * 0.2f, height * 0.8f)); moveTo(Offset(width * 0.3f, height * 0.8f)) }
        compose.waitForIdle()
        val afterStart = rootCompositions.get()
        repeat(5) { step ->
            timeline.performTouchInput { moveTo(Offset(width * (0.4f + step * 0.1f), height * 0.8f)) }
            compose.waitForIdle()
        }
        assertEquals("delta events must stay in the timeline child", afterStart, rootCompositions.get())
        assertEquals(0, interactions)
        timeline.performTouchInput { up() }
        compose.waitForIdle()
        assertEquals(1, interactions)
        assertEquals(1, seeks.size)
        assertEquals(96.0, seeks.single(), 0.5)
        compose.onNodeWithText("root=false:1").assertExists()
    }

    @Test
    fun permissionChangeCancelsScrubWithoutSeeking() {
        verifyScrubCancellation(changePermission = true)
    }

    @Test
    fun durationChangeCancelsScrubWithoutSeeking() {
        verifyScrubCancellation(changePermission = false)
    }

    @Test
    fun sourceChangeCancelsScrubWithoutSeekingOldEpisode() {
        verifyScrubCancellation(changePermission = false, changeSource = true)
    }

    @Test
    fun pointerCancellationDoesNotCommitSeek() {
        verifyScrubCancellation(changePermission = false, cancelPointer = true)
    }

    private fun verifyScrubCancellation(changePermission: Boolean, changeSource: Boolean = false, cancelPointer: Boolean = false) {
        val state = MutableStateFlow<PlaybackViewState>(ready)
        var enabled by mutableStateOf(true)
        val seeks = mutableListOf<Double>()
        var interactions = 0
        compose.setContent {
            var scrubbing by remember { mutableStateOf(false) }
            AniPlayerTheme {
                Column {
                    Text("scrubbing=$scrubbing")
                    PlayerTimelineControls(state, true, enabled, { seeks += it }, { interactions++ },
                        { scrubbing = it }, Modifier.testTag("timeline"))
                }
            }
        }
        val timeline = compose.onNodeWithTag("timeline")
        timeline.performTouchInput { down(Offset(width * 0.2f, height * 0.8f)); moveTo(Offset(width * 0.4f, height * 0.8f)) }
        compose.waitForIdle()
        compose.onNodeWithText("scrubbing=true").assertExists()
        if (cancelPointer) timeline.performTouchInput { cancel() }
        else compose.runOnIdle {
            if (changePermission) enabled = false
            else if (changeSource) state.value = ready.copy(source = ready.source.copy(url = "https://example.test/new-episode.mp4"))
            else state.value = ready.copy(durationSeconds = 180.0)
        }
        compose.waitForIdle()
        compose.onNodeWithText("scrubbing=false").assertExists()
        assertEquals(0, seeks.size)
        assertEquals(0, interactions)
        if (!cancelPointer) timeline.performTouchInput { cancel() }
    }

    @Test
    fun pausedSeekImmediatelyUpdatesDisplayedTimeline() {
        val state = MutableStateFlow<PlaybackViewState>(ready.copy(playing = false))
        compose.setContent {
            AniPlayerTheme {
                PlayerTimelineControls(state, true, true, {}, {}, {})
            }
        }
        compose.runOnIdle { state.value = ready.copy(playing = false, positionSeconds = 95.0, bufferedSeconds = 100.0) }
        compose.waitForIdle()
        compose.onNodeWithText("01:35").assertExists()
    }
}
