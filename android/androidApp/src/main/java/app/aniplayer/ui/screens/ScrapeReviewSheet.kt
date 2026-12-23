package app.aniplayer.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.ScrapeResolveRequest
import app.aniplayer.shared.model.ScrapeReview
import kotlinx.coroutines.launch

/**
 * 刮削确认弹窗（与网页版 ScrapeReviewModal 同构）：
 * 候选列表（标题/来源/年份/置信度，逐个「采用」）、按来源 ID 指定、
 * 暂时忽略 / 重新刮削。只有确认后才采用元数据，媒体文件不动。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ScrapeReviewSheet(
    client: AniPlayerClient,
    itemId: Long,
    onDismiss: () -> Unit,
    onDone: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var review by remember { mutableStateOf<ScrapeReview?>(null) }
    var loading by remember { mutableStateOf(true) }
    var provider by remember { mutableStateOf("bangumi") }
    var providerId by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }

    fun load() {
        scope.launch {
            runCatching { client.services.scrapeReviews() }
                .onSuccess { payload ->
                    review = payload.items.firstOrNull { it.item.id == itemId }
                    loading = false
                }
                .onFailure {
                    loading = false
                    error = it.message ?: "读取失败"
                }
        }
    }
    LaunchedEffect(itemId) { load() }

    fun resolve(payload: ScrapeResolveRequest) {
        if (busy) return
        busy = true
        error = ""
        scope.launch {
            runCatching { client.services.resolveScrapeReview(itemId, payload) }
                .onSuccess { onDone() }
                .onFailure { error = it.message ?: "处理失败" }
            busy = false
        }
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = if (app.aniplayer.ui.theme.ThemeState.liquidGlass) {
            androidx.compose.ui.graphics.Color.Transparent
        } else MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp).padding(bottom = 24.dp)) {
            Text("确认刮削结果", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(6.dp))
            when {
                loading -> Text(
                    "正在读取待确认条目…",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                review == null -> Text(
                    "这项确认已经处理，或媒体目录当前离线。",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                else -> {
                    val group = review!!
                    Text(
                        group.displayTitle
                            ?: group.item.folderName.ifBlank { group.item.title },
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold,
                    )
                    group.mediaPath?.takeIf { it.isNotBlank() }?.let { path ->
                        Text(
                            path,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    Text(
                        "匹配置信度不足。只有确认后才会采用元数据，媒体文件不会被改名或移动。",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.height(10.dp))
                    LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        items(group.candidates, key = { it.id }) { candidate ->
                            Column(
                                Modifier
                                    .fillMaxWidth()
                                    .background(
                                        MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f),
                                        androidx.compose.foundation.shape.RoundedCornerShape(12.dp),
                                    )
                                    .padding(10.dp),
                            ) {
                                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth()) {
                                    Column(Modifier.weight(1f)) {
                                        Text(candidate.title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                                        Text(
                                            "${candidate.provider.uppercase()} #${candidate.providerId}" +
                                                (candidate.year?.let { " · $it" } ?: ""),
                                            style = MaterialTheme.typography.labelSmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                        candidate.llmExplanation?.let {
                                            Text(
                                                it,
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                maxLines = 3,
                                                overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                                            )
                                        }
                                    }
                                    Text(
                                        "${(candidate.score * 100).toInt()}%",
                                        style = MaterialTheme.typography.titleSmall,
                                        fontWeight = FontWeight.Bold,
                                        color = MaterialTheme.colorScheme.primary,
                                    )
                                }
                                TextButton(
                                    enabled = !busy,
                                    onClick = { resolve(ScrapeResolveRequest(action = "accept", candidateId = candidate.id)) },
                                ) { Text("采用该候选") }
                            }
                        }
                    }
                    Spacer(Modifier.height(10.dp))
                    HorizontalDivider()
                    Spacer(Modifier.height(10.dp))
                    Text("按来源 ID 指定", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                        OutlinedTextField(
                            value = providerId,
                            onValueChange = { providerId = it.filter(Char::isDigit) },
                            label = { Text(if (provider == "bangumi") "Bangumi 条目 ID" else "TMDB 条目 ID") },
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        TextButton(
                            onClick = {
                                provider = if (provider == "bangumi") "tmdb" else "bangumi"
                                providerId = ""
                            },
                        ) { Text(if (provider == "bangumi") "切 TMDB" else "切 Bangumi") }
                        TextButton(
                            enabled = !busy && providerId.isNotBlank(),
                            onClick = {
                                resolve(
                                    ScrapeResolveRequest(
                                        action = "accept",
                                        provider = provider,
                                        providerId = providerId,
                                    ),
                                )
                            },
                        ) { Text("读取并采用") }
                    }
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        TextButton(enabled = !busy, onClick = { resolve(ScrapeResolveRequest(action = "ignore")) }) { Text("暂时忽略") }
                        TextButton(enabled = !busy, onClick = { resolve(ScrapeResolveRequest(action = "rescrape")) }) { Text("重新刮削") }
                    }
                }
            }
            if (error.isNotEmpty()) {
                Spacer(Modifier.height(6.dp))
                Text(error, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.labelSmall)
            }
        }
    }
}
