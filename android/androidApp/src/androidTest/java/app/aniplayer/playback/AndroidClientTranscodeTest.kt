package app.aniplayer.playback

import android.net.Uri
import android.view.TextureView
import androidx.annotation.OptIn
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.MainActivity
import app.aniplayer.shared.model.PlaybackSource
import app.aniplayer.shared.model.VideoFile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

/** Synthetic local MKV with a 640x360 H.264 track and audio that needs conversion to AAC. */
@OptIn(UnstableApi::class)
class AndroidClientTranscodeTest {
    @Test fun playsLocalSegmentsFromResumeAcrossDiscontinuityToEnd() = runBlocking {
        val url = InstrumentationRegistry.getArguments().getString("clientTranscodeFixture")
        assumeTrue("Explicit local fixture required", !url.isNullOrBlank())
        verifyResume(requireNotNull(url), VideoFile(width = 640, height = 360, audioCodec = "vorbis"))
    }

    @Test fun playsHi10pUsingSoftwareDecodeAcrossDiscontinuity() = runBlocking {
        val args = InstrumentationRegistry.getArguments()
        val url = args.getString("clientTranscodeSoftwareFixture")
        assumeTrue("Explicit local Hi10P fixture required", !url.isNullOrBlank())
        verifyResume(requireNotNull(url), VideoFile(
            size = requireNotNull(args.getString("clientTranscodeSoftwareFixtureBytes")).toLong(),
            width = args.getString("clientTranscodeSoftwareWidth")?.toInt() ?: 640,
            height = args.getString("clientTranscodeSoftwareHeight")?.toInt() ?: 360,
            codecName = "h264", pixelFormat = "yuv420p10le", audioCodec = "flac",
        ))
    }

    @Test fun playsAviUsingSoftwareDemuxAcrossDiscontinuity() = runBlocking {
        val args = InstrumentationRegistry.getArguments()
        val url = args.getString("clientTranscodeAviFixture")
        assumeTrue("Explicit local AVI fixture required", !url.isNullOrBlank())
        verifyResume(requireNotNull(url), VideoFile(
            size = requireNotNull(args.getString("clientTranscodeAviFixtureBytes")).toLong(),
            width = 640, height = 360, codecName = "mpeg4", audioCodec = "mp3",
        ))
    }

    @Test fun playsCommonLegacyContainerMatrix() = runBlocking {
        val samples = InstrumentationRegistry.getArguments().getString("clientTranscodeContainerMatrix")
        assumeTrue("Explicit local format fixtures required", !samples.isNullOrBlank())
        for (sample in requireNotNull(samples).split(",")) {
            val (url, size, videoCodec, audioCodec) = sample.split("|")
            println("CLIENT_TRANSCODE_INPUT ${Uri.parse(url).lastPathSegment}")
            verifyResume(url, VideoFile(
                size = size.toLong(), width = 640, height = 360, codecName = videoCodec, audioCodec = audioCodec,
            ))
        }
    }

    @Test fun keepsTextureUntilPausedSeekAndReplacementRender() = runBlocking {
        val fixture = InstrumentationRegistry.getArguments().getString("frameHoldFixture")
        assumeTrue("Explicit local frame fixture required", !fixture.isNullOrBlank())
        val url = requireNotNull(fixture)
        require(Uri.parse(url).host in setOf("10.0.2.2", "127.0.0.1"))
        val platform = AndroidPlatformPlayer(InstrumentationRegistry.getInstrumentation().targetContext, CookieJar.NO_COOKIES)
        val activity = ActivityScenario.launch(MainActivity::class.java)
        suspend fun awaitPicture(positionMs: Long) = withTimeout(12_000) {
            while (!withContext(Dispatchers.Main) {
                val player = requireNotNull(platform.currentPlayer())
                player.playerError?.let { throw it }
                platform.hasPicture.value && platform.heldPicture.value == null &&
                    kotlin.math.abs(player.currentPosition - positionMs) <= 250 &&
                    (player.videoDecoderCounters?.renderedOutputBufferCount ?: 0) > 0
            }) delay(20)
        }
        try {
            activity.onActivity {
                val texture = TextureView(it)
                it.setContentView(texture)
                platform.attachVideoTextureView(texture)
            }
            val source = PlaybackSource(url, 0.0, 28.0, isHls = false)
            platform.prepare(source, 1.0)
            awaitPicture(1_000)
            withContext(Dispatchers.Main) {
                assertNull(platform.heldPicture.value)
                platform.seekInteractively(18.0)
                val held = platform.heldPicture.value
                assertNotNull(held)
                checkNotNull(held)
                val samples = (1..8).map { held.getPixel(held.width * it / 9, held.height / 2) }
                assertTrue("The held image must contain a visible picture", samples.toSet().size > 2)
            }
            awaitPicture(18_000)
            withContext(Dispatchers.Main) {
                platform.prepare(source, 20.0)
                assertNotNull(platform.heldPicture.value)
            }
            awaitPicture(20_000)
        } finally {
            platform.release()
            activity.close()
        }
    }

    private suspend fun verifyResume(url: String, file: VideoFile) {
        require(Uri.parse(url).host in setOf("10.0.2.2", "127.0.0.1"))
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val jar = object : CookieJar {
            override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) = Unit
            override fun loadForRequest(url: HttpUrl): List<Cookie> = listOf(
                Cookie.Builder().name("fixture").value("ok").hostOnlyDomain(url.host).path("/").build(),
            )
        }
        val platform = AndroidPlatformPlayer(context, jar)
        val activity = ActivityScenario.launch(MainActivity::class.java)
        var asset: app.aniplayer.shared.playback.ClientTranscodeAsset? = null
        try {
            activity.onActivity {
                val texture = TextureView(it)
                it.setContentView(texture)
                platform.attachVideoTextureView(texture)
            }
            asset = requireNotNull(platform.openClientTranscode(
                url, file, 16.0, 8.4,
            ))
            platform.prepare(PlaybackSource(asset.url, 0.0, 16.0, isHls = true), 8.4)
            platform.setMuted(true)
            platform.play()
            withTimeout(30_000) {
                while (true) {
                    val ended = withContext(Dispatchers.Main) {
                        val player = requireNotNull(platform.currentPlayer())
                        player.playerError?.let { throw it }
                        if (player.playbackState != Player.STATE_ENDED) return@withContext false
                        assertEquals(requireNotNull(file.width), player.videoSize.width)
                        assertEquals(requireNotNull(file.height), player.videoSize.height)
                        assertTrue(player.currentPosition >= 15_900)
                        val frames = player.videoDecoderCounters?.renderedOutputBufferCount ?: 0
                        val audio = player.audioDecoderCounters?.renderedOutputBufferCount ?: 0
                        println("CLIENT_TRANSCODE_PROBE reached ${player.currentPosition}ms with $frames video frames and $audio audio buffers")
                        assertTrue("Video must continue across the segment boundary", frames >= 100)
                        assertTrue("Converted audio must play", audio > 20)
                        true
                    }
                    if (ended) break
                    delay(50)
                }
            }
        } finally {
            platform.release()
            asset?.close()
            activity.close()
        }
    }
}
