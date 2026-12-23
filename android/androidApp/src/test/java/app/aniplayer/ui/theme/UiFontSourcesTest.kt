package app.aniplayer.ui.theme

import app.aniplayer.shared.model.UiFontEntry
import org.junit.Assert.*
import org.junit.Test
import java.io.ByteArrayInputStream

class UiFontSourcesTest {
    @Test fun localChoicesNeverNeedAnAssetAndWebNamesArePreserved() {
        assertEquals(setOf("default", "rounded", "fangsong"), bundledUiFaces.values.filter { it.path == null }.map { it.id }.toSet())
        assertEquals(mapOf(
            "dengxian" to "/static/fonts/Deng.ttf",
            "yahei" to "/static/fonts/msyh.ttc",
            "childfun" to "/static/fonts/ui/ChildFunSans.ttf",
            "xiaolai" to "/static/fonts/ui/Xiaolai-Regular.ttf",
            "yozai" to "/static/fonts/ui/Yozai-Regular.ttf",
        ), bundledUiFaces.filterValues { it.path != null }.mapValues { it.value.path })
    }

    @Test fun customChoicesRequireMatchingSameServerRelativeFileAndSupportedExtension() {
        fun entry(path: String, size: Long = 1) = UiFontEntry(id = "Book", url = path, size = size)
        val prefix = "/static/fonts/ui/"
        for (ext in listOf("ttf", "OTF", "ttc", "woff", "woff2")) {
            val url = prefix + "Book." + ext
            assertEquals(url, uploadedFace(entry(url))?.path)
        }
        for (path in listOf(
            "https://test.example/Book.ttf", "//test.example/Book.ttf", "/static/fonts/Book.ttf",
            prefix + "../Book.ttf", prefix + "Sub/Book.ttf", prefix + "Other.ttf", prefix + "%2fBook.ttf",
            prefix + "Book.ttf?q=1", prefix + "Book.ttf#fragment", prefix + "Book.ttf.tmp", prefix + "Book.json",
        )) assertNull(path, uploadedFace(entry(path)))
        assertNull(uploadedFace(entry(prefix + "Book.ttf", MAX_FONT_BYTES.toLong() + 1)))
        assertFalse(validUploadName("fangsong.ttf"))
        assertFalse(validUploadName("a".repeat(49) + ".ttf"))
        assertFalse(validUploadName("name\\Book.otf"))
        assertTrue(validUploadName("New-face_2.OTF"))
    }

    @Test fun fontsAreScopedByServerAccountAndExactPath() {
        fun key(server: String = "https://a.test", account: String = "owner", ext: String = "ttf") =
            fontCacheKey(server, account, "/static/fonts/ui/book." + ext)
        assertEquals(key(), key(server = "https://a.test/"))
        assertEquals(5, setOf(key(), key(account = "guest"), key(server = "https://b.test"),
            key(server = "https://a.test:8443"), key(ext = "otf")).size)
        assertTrue(key().matches(Regex("[0-9a-f]{64}")))
    }

    @Test fun sizeChecksAlsoApplyToUnknownOrIncorrectDocumentLengths() {
        fun upload(size: Int, declared: Long?) = readFontUpload(ByteArrayInputStream(ByteArray(size)), declared, 100_000)
        assertEquals(100_000, upload(100_000, -1L).size)
        assertEquals(90_000, upload(90_000, null).size)
        assertEquals(42, upload(42, 42).size)
        for ((size, declared) in listOf(0 to null, 8 to 9L, 8 to 7L, 100_001 to null, 1 to 100_001L)) {
            assertTrue(runCatching { upload(size, declared) }.isFailure)
        }
    }
}
