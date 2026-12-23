package app.aniplayer.platform

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.util.concurrent.TimeUnit

/**
 * 追番新集的后台检查: 系统调度(约 15 分钟一次, 带网络约束), 应用打开时另有
 * 前台即时检查兜底。开关关闭时本 worker 直接空转成功, 不做网络请求。
 */
class EpisodeReleaseWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val context = applicationContext
        if (!NotificationPrefs.enabled(context)) return Result.success()
        return try {
            EpisodeReleaseNotifier.fetchAndPost(context)
            Result.success()
        } catch (_: Exception) {
            // 未登录/网络不可达等: 留给下个周期, 指数退避。
            if (runAttemptCount < 3) Result.retry() else Result.success()
        }
    }

    companion object {
        private const val WORK_NAME = "episode-release-check"

        /** 幂等调度: 已注册则 KEEP, 应用每次启动都调用以对齐开关状态。 */
        fun schedule(context: Context) {
            val request = PeriodicWorkRequestBuilder<EpisodeReleaseWorker>(15, TimeUnit.MINUTES)
                .setConstraints(
                    Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build(),
                )
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 10, TimeUnit.MINUTES)
                .build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                WORK_NAME,
                ExistingPeriodicWorkPolicy.KEEP,
                request,
            )
        }
    }
}
