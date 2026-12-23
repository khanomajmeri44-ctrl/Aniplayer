package app.aniplayer.playback

import java.io.IOException
import java.nio.ByteBuffer
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test

class FragmentedLocalMp4Test {
    @Test fun offsetsAreRelativeToSegmentAfterSeparatingTheInitBox() {
        val init = box("ftyp") + box("moov")
        val trackHeader = ByteBuffer.allocate(16).putInt(1).putInt(1).putLong(init.size.toLong())
        val fragment = box("moof", box("traf", box("tfhd", trackHeader.array()))) + box("mdat")
        val output = splitFragmentedMp4(init + fragment)

        assertArrayEquals(init, output.init)
        assertEquals(fragment.size, output.media.size)
        assertEquals(0L, ByteBuffer.wrap(output.media).getLong(32))
        assertEquals(init.size.toLong(), ByteBuffer.wrap(fragment).getLong(32))
    }

    @Test(expected = IOException::class)
    fun rejectsTruncatedTrackHeader() {
        splitFragmentedMp4(box("moov") + box("moof", box("traf", box("tfhd", byteArrayOf(0, 0, 0, 1)))))
    }

    private fun box(type: String, contents: ByteArray = byteArrayOf()) =
        ByteBuffer.allocate(8 + contents.size)
            .putInt(8 + contents.size)
            .put(type.encodeToByteArray())
            .put(contents)
            .array()
}
