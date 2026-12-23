package app.aniplayer.playback

import android.content.Context
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.exoplayer.source.SingleSampleMediaSource

/** Fixed-timestamp external VTT must not acquire progressive-live retry semantics. */
@OptIn(UnstableApi::class)
@Suppress("DEPRECATION")
internal class PlaybackMediaSourceFactory private constructor(
    private val dataSourceFactory: DataSource.Factory,
    private val primaryFactory: DefaultMediaSourceFactory,
) : MediaSource.Factory by primaryFactory {
    constructor(context: Context, dataSourceFactory: DataSource.Factory) : this(
        dataSourceFactory, DefaultMediaSourceFactory(context).setDataSourceFactory(dataSourceFactory),
    )

    override fun createMediaSource(mediaItem: MediaItem): MediaSource {
        val subtitles = mediaItem.localConfiguration?.subtitleConfigurations.orEmpty()
        // Keep unsupported formats on Media3's normal path. AniPlayer's sidecar contract is VTT.
        if (subtitles.isEmpty() || subtitles.any { it.mimeType != MimeTypes.TEXT_VTT }) {
            return primaryFactory.createMediaSource(mediaItem)
        }
        val primary = primaryFactory.createMediaSource(
            mediaItem.buildUpon().setSubtitleConfigurations(emptyList()).build(),
        )
        val sources = subtitles.map { subtitle ->
            // Public Media3 1.11 whole-file source prepares its text track without HTTP and
            // retries the same immutable file without reporting a t=0 AV discontinuity.
            // Retain Media3 error propagation; missing subtitles must not count as success.
            SingleSampleMediaSource.Factory(dataSourceFactory)
                .setTreatLoadErrorsAsEndOfStream(false)
                .createMediaSource(subtitle, C.TIME_UNSET)
        }
        // Primary timeline remains authoritative: no clipping or offset changes.
        // A whole-file source reports no next segment while its request is in flight, so
        // Media3's standard merging loader can keep requesting primary AV segments.
        return MergingMediaSource(primary, *sources.toTypedArray())
    }
}
