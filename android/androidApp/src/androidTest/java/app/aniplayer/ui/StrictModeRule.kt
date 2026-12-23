package app.aniplayer.ui

import android.os.StrictMode
import org.junit.rules.TestRule
import org.junit.runner.Description
import org.junit.runners.model.Statement

/**
 * 主线程 IO 哨兵：磁盘读/写/网络违规只打 `StrictMode policy violation` 日志，
 * 不改变用例结果。用于在综合 UI 用例里发现主线程 IO 回归。
 */
class StrictModeRule : TestRule {
    override fun apply(base: Statement, description: Description): Statement = object : Statement() {
        override fun evaluate() {
            StrictMode.setThreadPolicy(
                StrictMode.ThreadPolicy.Builder()
                    .detectDiskReads()
                    .detectDiskWrites()
                    .detectNetwork()
                    .penaltyLog()
                    .build(),
            )
            StrictMode.setVmPolicy(
                StrictMode.VmPolicy.Builder()
                    .detectLeakedClosableObjects()
                    .penaltyLog()
                    .build(),
            )
            base.evaluate()
        }
    }
}
