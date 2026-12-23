package app.aniplayer.ui.screens

import kotlin.math.abs
import org.json.JSONArray

/** Match only one unambiguous provider chapter within the correct type. */
internal fun selectBgmEpisodeId(
    dataArr: JSONArray,
    episode: Double,
    episodeOriginalName: String?,
    episodeName: String?,
    episodeKind: String = "tv",
): Int {
    val type = if (episodeKind == "sp") 1 else 0
    val numbered = mutableSetOf<Int>()
    val named = mutableSetOf<Int>()
    for (index in 0 until dataArr.length()) {
        val row = dataArr.optJSONObject(index) ?: continue
        if (row.optInt("type", 0) != type) continue
        val id = row.optInt("id", 0)
        if (id <= 0) continue
        val official = row.optDouble("sort").takeIf { it > 0 } ?: row.optDouble("ep")
        if (abs(official - episode) < 0.001) numbered.add(id)
        if ((!episodeOriginalName.isNullOrBlank() && row.optString("name") == episodeOriginalName) ||
            (!episodeName.isNullOrBlank() && row.optString("name_cn") == episodeName)
        ) named.add(id)
    }
    return numbered.singleOrNull()
        ?: named.filter { numbered.isEmpty() || it in numbered }.singleOrNull()
        ?: 0
}
