package app.aniplayer.shared.model

import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertTrue

/** 用隔离 dev 后端实际返回的 payload 形状锁住 Mikan 详情解析。 */
class MikanDetailPayloadTest {
    private val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        coerceInputValues = true
    }

    @Test
    fun parsesRealMikanDetailShape() {
        val payload = """
            {"ok":true,"item":{"id":7000,"title":"当季新番作品 1","cover":"/static/monitor-hero.png",
             "summary":"这是一部当季新番的简介，来自 Bangumi。",
             "bangumi":{"id":8000,"score":7.9,"total":888,"url":"https://bangumi.tv/subject/1"},
             "groups":[{"id":611,"name":"雪风字幕组","updated_text":"更新至第 8 集 · 简体内字","subscribed":false},
                       {"id":612,"name":"薄荷字幕组","updated_text":"更新至第 8 集 · 繁体内字","subscribed":false}],
             "already_subscribed":false}}
        """.trimIndent()
        val parsed = json.decodeFromString(MikanDetailPayload.serializer(), payload)
        val detail = parsed.resolved
        assertNotNull(detail)
        assertEquals("当季新番作品 1", detail.title)
        assertEquals("/static/monitor-hero.png", detail.bestImage)
        assertEquals(2, detail.groups.size)
        assertEquals(611, detail.groups.first().id)
        assertTrue(!detail.alreadySubscribed)
    }
}
