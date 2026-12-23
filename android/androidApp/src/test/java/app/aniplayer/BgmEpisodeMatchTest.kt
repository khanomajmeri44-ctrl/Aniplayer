package app.aniplayer

import app.aniplayer.ui.screens.selectBgmEpisodeId
import org.junit.Assert.assertEquals
import org.junit.Test

/** 锁住 bgm 集匹配：集号精确匹配优先，跨季编号不一致时按原名/译名兜底。 */
class BgmEpisodeMatchTest {

    private val data = org.json.JSONObject(
        """
        {"data":[
          {"id":1624219,"ep":1,"type":0,"name":"新しい日々","name_cn":"崭新的日子"},
          {"id":1624220,"ep":2,"type":0,"name":"進化する迷宮","name_cn":"进化的迷宫"},
          {"id":1654624,"ep":21,"type":0,"name":"勇者クロノア・後編","name_cn":"勇者克洛诺亚 后篇"}
        ]}
        """,
    ).getJSONArray("data")

    @Test
    fun exactEpisodeNumberWins() {
        assertEquals(1654624, selectBgmEpisodeId(data, 21.0, null, null))
        assertEquals(1624219, selectBgmEpisodeId(data, 1.0, null, null))
    }

    @Test
    fun globalNumberingFallsBackToOriginalName() {
        // 应用侧跨季全局编号(86)不在 bgm 季内编号(1-24)里 → 按原名对齐
        assertEquals(1624219, selectBgmEpisodeId(data, 86.0, "新しい日々", null))
        // 译名兜底
        assertEquals(1654624, selectBgmEpisodeId(data, 99.0, "不存在的原名", "勇者克洛诺亚 后篇"))
    }

    @Test
    fun unmatchedReturnsZero() {
        assertEquals(0, selectBgmEpisodeId(data, 99.0, "不存在", "不存在"))
        assertEquals(0, selectBgmEpisodeId(data, 99.0, null, null))
    }

    @Test fun keepsTvAndSpecialsDistinctAndNeverChoosesAnAmbiguousDiscussion() {
        val rows = org.json.JSONArray("""[
          {"id":6,"ep":1,"name":"First"},
          {"id":7,"type":1,"ep":0,"sort":1,"name":"First"},
          {"id":8,"type":1,"ep":0,"sort":2.5,"name":"Extra"},
          {"id":9,"type":2,"ep":1,"name":"First"}
        ]""")
        assertEquals(6, selectBgmEpisodeId(rows, 1.0, null, null))
        assertEquals(7, selectBgmEpisodeId(rows, 1.0, null, null, "sp"))
        assertEquals(8, selectBgmEpisodeId(rows, 2.5, null, null, "sp"))
        assertEquals(0, selectBgmEpisodeId(data, 1.0, "新しい日々", null, "sp"))
        rows.put(org.json.JSONObject("""{"id":10,"type":1,"sort":1,"name":"Extra"}"""))
        assertEquals(0, selectBgmEpisodeId(rows, 1.0, null, null, "sp"))
        assertEquals(7, selectBgmEpisodeId(rows, 1.0, "First", null, "sp"))
        assertEquals(0, selectBgmEpisodeId(rows, 3.0, "Extra", null, "sp"))
    }
}
