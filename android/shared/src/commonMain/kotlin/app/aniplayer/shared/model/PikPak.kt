package app.aniplayer.shared.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// ---- PikPak 救种任务（/api/v1/pikpak/rescue-tasks） ----

@Serializable
data class PikPakRescueTask(
    val hash: String = "",
    val name: String = "",
    val phase: String = "",
    @SerialName("phase_label") val phaseLabel: String = "",
    val progress: Double = 0.0,
    val size: Long = 0,
    @SerialName("completed_size") val completedSize: Long = 0,
    @SerialName("download_speed") val downloadSpeed: Double = 0.0,
    @SerialName("eta_seconds") val etaSeconds: Long = 0,
    @SerialName("queue_position") val queuePosition: Int = 0,
    @SerialName("submitted_at") val submittedAt: Double = 0.0,
    @SerialName("updated_at") val updatedAt: Double = 0.0,
    val retrieve: String = "",
    val failure: PikPakFailure? = null,
    val cleanup: String = "",
) {
    val needsAttention: Boolean
        get() = failure != null || phase == "error" || phase == "failed"

    val filterStatus: String
        get() = if (needsAttention) "failed" else "running"
}

@Serializable
data class PikPakFailure(
    val code: String = "",
    val message: String = "",
    val stage: String = "",
    val retry: String = "",
)

@Serializable
data class PikPakRescuePayload(
    val ok: Boolean = true,
    val enabled: Boolean = false,
    val bound: Boolean = false,
    @SerialName("proxy_ready") val proxyReady: Boolean = false,
    @SerialName("stalled_hours") val stalledHours: Double = 360.0,
    val items: List<PikPakRescueTask> = emptyList(),
    val failures: List<PikPakRescueTask> = emptyList(),
    @SerialName("rolling_enabled") val rollingEnabled: Boolean? = null,
    @SerialName("cleanup_pending") val cleanupPending: Int = 0,
    @SerialName("released_videos") val releasedVideos: Int = 0,
) {
    val rows: List<PikPakRescueTask>
        get() = items + failures

    val hasCleanupSummary: Boolean
        get() = cleanupPending > 0 || releasedVideos > 0
}
