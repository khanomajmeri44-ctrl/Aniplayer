package app.aniplayer.ui.screens

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.model.EpisodeExtra
import app.aniplayer.shared.network.AniPlayerApi
import kotlinx.coroutines.CancellationException

internal data class ExtrasState(
    val features: List<EpisodeExtra>,
    val groups: Map<String, List<EpisodeExtra>>,
    val active: String?,
    val expanded: Boolean,
    val toggle: () -> Unit,
    val choose: (String) -> Unit,
    val play: (EpisodeExtra) -> Unit,
    val retry: (() -> Unit)?,
)

@Composable
internal fun rememberEpisodeExtras(api: AniPlayerApi, id: Int): ExtrasState {
    var rows by remember(api, id) { mutableStateOf(emptyList<EpisodeExtra>()) }
    var retry by remember(api, id) { mutableIntStateOf(0) }
    var failed by remember(api, id) { mutableStateOf(false) }
    var expanded by rememberSaveable(id) { mutableStateOf(false) }
    var group by rememberSaveable(id) { mutableStateOf<String?>(null) }
    var selection by remember(api, id) { mutableStateOf<EpisodeExtra?>(null) }
    LaunchedEffect(api, id, retry) {
        failed = false
        try {
            rows = api.episodeExtras(id).items.filter { it.id.matches(Regex("[0-9a-f]{64}")) }.distinctBy { it.id }
        } catch (e: CancellationException) {
            throw e
        } catch (e: AniPlayerException) {
            failed = e !is AniPlayerException.Http || e.status !in listOf(401, 403, 404)
        }
    }
    selection?.let { row ->
        key(id, row.id) { ExtraPlayer(row, api.extraUrl(id, row.id)) { selection = null } }
    }
    val groups = remember(rows) {
        val order = listOf("PV / CM", "OP / ED", "CD", "声音特典", "菜单", "其他特典")
        rows.filterNot { it.featured }.groupBy { it.group }.entries
            .sortedBy { order.indexOf(it.key) }.associate { it.key to it.value }
    }
    return ExtrasState(rows.filter { it.featured }, groups, group?.takeIf { it in groups } ?: groups.keys.firstOrNull(),
        expanded, { expanded = !expanded }, { group = it }, { selection = it }, if (failed) ({ retry++ }) else null)
}

internal fun LazyListScope.episodeExtras(state: ExtrasState) {
    state.retry?.let { retry -> item { TextButton(onClick = retry) { Text("重试加载附加资源") } } }
    if (state.features.isNotEmpty()) {
        item { Text("特别篇", style = MaterialTheme.typography.titleMedium) }
        items(state.features, key = { "special-" + it.id }) { ExtraRow(it, state.play) }
    }
    if (state.groups.isEmpty()) return
    item(key = "extras") {
        Column {
            HorizontalDivider()
            Row(Modifier.fillMaxWidth().clickable(onClick = state.toggle).heightIn(min = 52.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Icon(Icons.Rounded.Layers, null, Modifier.size(18.dp), tint = MaterialTheme.colorScheme.primary)
                Text("附加资源", style = MaterialTheme.typography.titleSmall)
                Text(state.groups.keys.joinToString(" · "), Modifier.weight(1f), maxLines = 1,
                    overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                Text("${state.groups.values.sumOf { it.size }} 项", style = MaterialTheme.typography.labelMedium)
                Icon(if (state.expanded) Icons.Rounded.ExpandLess else Icons.Rounded.ExpandMore,
                    if (state.expanded) "收起" else "展开")
            }
        }
    }
    if (!state.expanded) return
    if (state.groups.size > 1) item {
        LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            items(state.groups.keys.toList(), key = { it }) { name ->
                CatalogFilterButton(state.active == name, { state.choose(name) }, "$name ${state.groups[name]?.size}")
            }
        }
    }
    items(state.groups[state.active].orEmpty(), key = { "bonus-" + it.id }) { ExtraRow(it, state.play) }
}

@Composable
private fun ExtraRow(row: EpisodeExtra, play: (EpisodeExtra) -> Unit) {
    Surface(onClick = { play(row) }, shape = RoundedCornerShape(14.dp),
        color = if (row.featured) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surface.copy(alpha = 0.52f)) {
        Row(Modifier.fillMaxWidth().heightIn(min = 58.dp).padding(10.dp), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Icon(if (row.audio) Icons.Rounded.Album else Icons.Rounded.Movie, null, tint = MaterialTheme.colorScheme.primary)
            Column(Modifier.weight(1f)) {
                Text(row.name, style = MaterialTheme.typography.bodyMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
                val duration = row.duration.toInt()
                Text(listOf(row.album, row.name.substringAfterLast('.').uppercase(),
                    if (duration > 0) "%d:%02d".format(duration / 60, duration % 60) else "",
                    if (row.size <= 0) "" else if (row.size < 1048576) ((row.size + 1023) / 1024).toString() + " KB" else "%.1f MB".format(row.size / 1048576.0)).filter { it.isNotBlank() }.joinToString(" · "),
                    maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Icon(Icons.Rounded.PlayArrow, "播放", tint = MaterialTheme.colorScheme.primary)
        }
    }
}
