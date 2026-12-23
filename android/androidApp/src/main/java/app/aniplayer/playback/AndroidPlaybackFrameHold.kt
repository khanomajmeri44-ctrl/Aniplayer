package app.aniplayer.playback

import android.graphics.Bitmap
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.TextureView
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlin.math.roundToInt

/** Retains the last visible texture until the next renderer frame reaches the UI. */
internal class AndroidPlaybackFrameHold {
    private val main = Handler(Looper.getMainLooper())
    private val holding = MutableStateFlow<Bitmap?>(null)
    private val picture = MutableStateFlow(false)
    val held = holding.asStateFlow()
    val hasPicture = picture.asStateFlow()
    private var transitionAt = 0L
    private var surface: TextureView? = null
    private val discard = Runnable { holding.value = null }

    fun attach(view: TextureView?) {
        if (surface === view) return
        surface = view
        picture.value = false
    }

    fun capture(): Bitmap? {
        if (holding.value != null) return holding.value
        val view = surface?.takeIf { picture.value && it.isAvailable && it.width > 0 && it.height > 0 } ?: return null
        val scale = minOf(1.0, 960.0 / view.width, 540.0 / view.height)
        return runCatching {
            view.getBitmap((view.width * scale).roundToInt().coerceAtLeast(1),
                (view.height * scale).roundToInt().coerceAtLeast(1))
        }.getOrNull()?.also { holding.value = it }
    }

    fun transitioning() {
        capture()
        transitionAt = SystemClock.elapsedRealtime()
        main.removeCallbacks(discard)
        if (holding.value != null) main.postDelayed(discard, 15_000)
    }

    fun rendered(renderTimeMs: Long) {
        if (renderTimeMs < transitionAt) return
        val view = surface ?: return
        val expected = transitionAt
        view.postOnAnimation {
            if (expected != transitionAt || view !== surface) return@postOnAnimation
            picture.value = true
            main.removeCallbacks(discard)
            discard.run()
        }
    }

    fun reset() {
        transitionAt = SystemClock.elapsedRealtime()
        main.removeCallbacks(discard)
        discard.run()
        picture.value = false
    }
}
