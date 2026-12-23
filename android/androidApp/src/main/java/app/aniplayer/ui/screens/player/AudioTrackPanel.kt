package app.aniplayer.ui.screens.player

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import app.aniplayer.shared.playback.PlaybackAudioOptions

@Composable
internal fun AudioTrackPanel(options: PlaybackAudioOptions, onSelect: (Int?) -> Unit) {
    Column(Modifier.verticalScroll(rememberScrollState())) {
        ModernSelectionRow(
            title = "自动",
            selected = options.selectedStreamIndex == null,
            onClick = { onSelect(null) },
        )
        options.tracks.forEachIndexed { ordinal, track ->
            ModernSelectionRow(
                title = track.displayTitle(ordinal + 1),
                subtitle = track.displayDetails,
                selected = options.selectedStreamIndex == track.streamIndex,
                onClick = { onSelect(track.streamIndex) },
            )
        }
    }
}
