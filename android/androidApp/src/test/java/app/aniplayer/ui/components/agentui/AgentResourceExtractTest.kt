package app.aniplayer.ui.components.agentui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AgentResourceExtractTest {

    @Test
    fun extractsAndDeduplicatesMagnetsTorrentAndQuarkLinks() {
        val hash = "0123456789abcdef0123456789abcdef01234567"
        val reply = """
            可复制以下磁力走夸克离线：
            ```
            magnet:?xt=urn:btih:$hash&dn=%5BLoliHouse%5D+Show+01-12
            ```
            重复链接：magnet:?xt=urn:btih:${hash.uppercase()}
            种子：https://example.org/batch.torrent?k=1
            夸克：https://pan.quark.cn/s/abc123XYZ
        """.trimIndent()
        val items = extractCopyableResources(reply)
        assertEquals(3, items.size)
        assertEquals("magnet", items[0].kind)
        assertEquals("复制磁力链接", items[0].label)
        assertEquals("[LoliHouse] Show 01-12", items[0].detail)
        assertEquals("torrent", items[1].kind)
        assertEquals("复制种子链接", items[1].label)
        assertEquals("quark", items[2].kind)
        assertEquals("复制夸克链接", items[2].label)
    }

    @Test
    fun numbersMultipleMagnetsAndIgnoresPlainChat() {
        val reply = "源1 magnet:?xt=urn:btih:${"a".repeat(40)}\n源2 magnet:?xt=urn:btih:${"b".repeat(40)}"
        val items = extractCopyableResources(reply)
        assertEquals(2, items.size)
        assertEquals("复制磁力链接 #1", items[0].label)
        assertEquals("复制磁力链接 #2", items[1].label)
        assertTrue(extractCopyableResources("今天想看轻松恋爱喜剧。").isEmpty())
    }
}
