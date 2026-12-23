package app.aniplayer.ui.screens.player

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.PlayCircle
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.PersonWorksPayload
import app.aniplayer.shared.model.ProductionStaff
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.ui.components.ErrorBanner
import app.aniplayer.ui.components.StatusPillBadge
import app.aniplayer.ui.screens.resolveCoverUrl
import app.aniplayer.ui.theme.GlassModalBottomSheet as ModalBottomSheet
import app.aniplayer.ui.theme.LightBlueSoft
import app.aniplayer.ui.theme.ScoreOrange
import app.aniplayer.ui.theme.StatusDownloading
import app.aniplayer.ui.theme.ThemeState
import app.aniplayer.ui.theme.liquidGlass
import coil3.compose.AsyncImage
import kotlin.math.roundToInt

/**
 * 番剧主创 / 制作人员列表（显示在声优列表上方，支持点击查看人物关联作品）。
 */
@Composable
internal fun StaffSection(
    staff: List<ProductionStaff>,
    onPersonClick: (Int) -> Unit,
) {
    var expanded by remember { mutableStateOf(false) }
    val displayCount = if (expanded) staff.size else minOf(3, staff.size)
    val visibleStaff = staff.take(displayCount)

    Column {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("主创 / 制作", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            if (staff.size > 3) {
                TextButton(
                    onClick = { expanded = !expanded },
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.secondary),
                ) {
                    Text(
                        if (expanded) "收起" else "展开",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.secondary,
                    )
                    Icon(
                        if (expanded) Icons.Default.KeyboardArrowUp else Icons.Default.KeyboardArrowDown,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.secondary,
                        modifier = Modifier.size(16.dp),
                    )
                }
            }
        }
        visibleStaff.forEach { member ->
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .clickable(enabled = member.id > 0) { onPersonClick(member.id) }
                    .padding(vertical = 6.dp, horizontal = 2.dp),
            ) {
                Surface(
                    shape = CircleShape,
                    color = LightBlueSoft,
                    modifier = Modifier.size(38.dp),
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        if (!member.avatar.isNullOrBlank()) {
                            AsyncImage(
                                model = resolveCoverUrl(member.avatar),
                                contentDescription = member.name,
                                contentScale = ContentScale.Crop,
                                modifier = Modifier.fillMaxSize(),
                            )
                        } else {
                            Text(
                                member.name.take(1),
                                color = MaterialTheme.colorScheme.secondary,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    }
                }
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(
                        member.name,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    val creditText = member.credits.joinToString(" · ") { c ->
                        if (c.episodes.isNullOrBlank()) c.relation else "${c.relation} (${c.episodes})"
                    }
                    if (creditText.isNotBlank()) {
                        Text(
                            creditText,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }
        if (!expanded && staff.size > displayCount) {
            Text(
                "展开全部 ${staff.size} 位主创人员",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.secondary,
                modifier = Modifier
                    .padding(top = 4.dp)
                    .clickable { expanded = true },
            )
        }
    }
}

/**
 * 人物（主创 / 声优）详情与关联作品弹窗（对应网页 PersonDetail）：
 * - 已入库作品直接跳转本地番剧详情
 * - 未入库作品一键跳转发现页搜索追番
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun PersonDetailSheet(
    client: AniPlayerClient,
    personId: Int,
    onDismiss: () -> Unit,
    onOpenLocal: (Int) -> Unit,
    onSearchDiscover: (String) -> Unit,
) {
    val uriHandler = LocalUriHandler.current
    var payload by remember(personId) { mutableStateOf<PersonWorksPayload?>(null) }
    var loading by remember(personId) { mutableStateOf(true) }
    var error by remember(personId) { mutableStateOf("") }

    LaunchedEffect(personId) {
        loading = true
        error = ""
        runCatching { client.services.personWorks(personId) }
            .onSuccess { payload = it }
            .onFailure { error = it.userFacingMessage() }
        loading = false
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = if (ThemeState.liquidGlass) Color.Transparent else MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        Column(
            Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 18.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (loading) {
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 24.dp),
                    horizontalArrangement = Arrangement.Center,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    CircularProgressIndicator(modifier = Modifier.size(20.dp), strokeWidth = 2.dp)
                    Spacer(Modifier.width(10.dp))
                    Text("正在加载人物资料与关联作品…", style = MaterialTheme.typography.bodySmall)
                }
            } else if (error.isNotBlank()) {
                ErrorBanner(error)
            } else {
                val data = payload
                val person = data?.person
                if (person != null) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Surface(shape = CircleShape, color = LightBlueSoft, modifier = Modifier.size(56.dp)) {
                            Box(contentAlignment = Alignment.Center) {
                                if (!person.avatar.isNullOrBlank()) {
                                    AsyncImage(
                                        model = resolveCoverUrl(person.avatar),
                                        contentDescription = person.name,
                                        contentScale = ContentScale.Crop,
                                        modifier = Modifier.fillMaxSize(),
                                    )
                                } else {
                                    Text(
                                        person.name.take(1),
                                        style = MaterialTheme.typography.titleMedium,
                                        fontWeight = FontWeight.Bold,
                                        color = MaterialTheme.colorScheme.secondary,
                                    )
                                }
                            }
                        }
                        Column(Modifier.weight(1f)) {
                            val primaryName = person.nameCn?.takeIf { it.isNotBlank() } ?: person.name
                            Text(primaryName, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                            if (!person.nameCn.isNullOrBlank() && person.nameCn != person.name) {
                                Text(person.name, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                        person.bangumiUrl?.takeIf { it.startsWith("http") }?.let { link ->
                            OutlinedButton(
                                onClick = { runCatching { uriHandler.openUri(link) } },
                                shape = RoundedCornerShape(12.dp),
                            ) {
                                Text("Bangumi", style = MaterialTheme.typography.labelSmall)
                                Spacer(Modifier.width(4.dp))
                                Icon(Icons.AutoMirrored.Filled.OpenInNew, contentDescription = null, modifier = Modifier.size(14.dp))
                            }
                        }
                    }

                    person.summary?.takeIf { it.isNotBlank() }?.let { bio ->
                        Text(
                            bio,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 5,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }

                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.45f))

                    val works = data.items
                    Text(
                        "参与作品（${works.size}）",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold,
                    )
                    if (works.isEmpty()) {
                        Text("暂无关联作品记录", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    } else {
                        works.forEach { work ->
                            val localId = work.localBangumiId
                            Surface(
                                onClick = {
                                    onDismiss()
                                    if (localId != null) onOpenLocal(localId) else onSearchDiscover(work.title)
                                },
                                shape = RoundedCornerShape(14.dp),
                                color = MaterialTheme.colorScheme.surfaceContainerHigh,
                                border = BorderStroke(0.7.dp, MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f)),
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Row(
                                    Modifier.fillMaxWidth().padding(10.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                                ) {
                                    Box(
                                        Modifier
                                            .width(48.dp)
                                            .aspectRatio(0.72f)
                                            .clip(RoundedCornerShape(8.dp)),
                                    ) {
                                        AsyncImage(
                                            model = resolveCoverUrl(work.cover),
                                            contentDescription = work.title,
                                            contentScale = ContentScale.Crop,
                                            modifier = Modifier.fillMaxSize(),
                                        )
                                    }
                                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                        Text(
                                            work.title,
                                            style = MaterialTheme.typography.bodyMedium,
                                            fontWeight = FontWeight.SemiBold,
                                            maxLines = 2,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                        val roleNames = work.roles.joinToString(" · ") { it.name }
                                        if (roleNames.isNotBlank()) {
                                            Text(
                                                roleNames,
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                maxLines = 1,
                                                overflow = TextOverflow.Ellipsis,
                                            )
                                        }
                                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                            work.rating?.takeIf { it > 0 }?.let { score ->
                                                val rounded = (score * 10).roundToInt() / 10.0
                                                StatusPillBadge(label = "★ $rounded", accentColor = ScoreOrange, textColor = ScoreOrange)
                                            }
                                            if (localId != null) {
                                                StatusPillBadge(label = "已在片库 · 查看", accentColor = StatusDownloading)
                                            } else {
                                                StatusPillBadge(label = "去发现页搜索", accentColor = MaterialTheme.colorScheme.secondary)
                                            }
                                        }
                                    }
                                    Icon(
                                        if (localId != null) Icons.Default.PlayCircle else Icons.Default.Search,
                                        contentDescription = null,
                                        tint = if (localId != null) StatusDownloading else MaterialTheme.colorScheme.secondary,
                                        modifier = Modifier.size(20.dp),
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
