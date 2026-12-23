package app.aniplayer.playback

import android.content.Context
import android.os.Looper
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.common.util.ExperimentalApi
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.Renderer
import androidx.media3.exoplayer.text.TextOutput
import androidx.media3.exoplayer.text.TextRenderer

/** Media3's public whole-file VTT path uses its same parser during text decoding. */
@OptIn(UnstableApi::class, ExperimentalApi::class)
@Suppress("DEPRECATION")
internal class PlaybackRenderersFactory(context: Context) : DefaultRenderersFactory(context) {
    override fun buildTextRenderers(
        context: Context,
        output: TextOutput,
        outputLooper: Looper,
        extensionRendererMode: Int,
        out: ArrayList<Renderer>,
    ) {
        super.buildTextRenderers(context, output, outputLooper, extensionRendererMode, out)
        // Extraction-produced Media3 cues retain their normal renderer path. Only raw sidecar
        // VTT needs this opt-in. Both paths use DefaultSubtitleParserFactory's WebvttParser.
        out.filterIsInstance<TextRenderer>().forEach { it.experimentalSetLegacyDecodingEnabled(true) }
    }
}
