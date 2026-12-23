package app.aniplayer.ui.components

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathFillType
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.path
import androidx.compose.ui.unit.dp

/**
 * 小寻专属图标：现代 AI 星芒语言。
 * 主星为四角凹弧星（竖向略拉长），右上伴一颗小星，构成「主伴星」构图，
 * 与常见单星 AI 标识形成区分。填充为纯黑，使用处通过 tint 染色。
 */
val AgentSparkle: ImageVector by lazy {
    ImageVector.Builder(
        name = "AgentSparkle",
        defaultWidth = 24.dp,
        defaultHeight = 24.dp,
        viewportWidth = 24f,
        viewportHeight = 24f,
    ).apply {
        // 主星：中心约 (10.5, 12.5)，四角凹弧
        path(
            fill = SolidColor(Color(0xFF000000)),
            pathFillType = PathFillType.NonZero,
        ) {
            moveTo(10.5f, 3.5f)
            curveTo(11.3f, 8.8f, 14.2f, 11.7f, 19.5f, 12.5f)
            curveTo(14.2f, 13.3f, 11.3f, 16.2f, 10.5f, 21.5f)
            curveTo(9.7f, 16.2f, 6.8f, 13.3f, 1.5f, 12.5f)
            curveTo(6.8f, 11.7f, 9.7f, 8.8f, 10.5f, 3.5f)
            close()
        }
        // 伴星：右上小星芒
        path(
            fill = SolidColor(Color(0xFF000000)),
            pathFillType = PathFillType.NonZero,
        ) {
            moveTo(18.9f, 2.4f)
            curveTo(19.2f, 4.0f, 20.0f, 4.8f, 21.6f, 5.1f)
            curveTo(20.0f, 5.4f, 19.2f, 6.2f, 18.9f, 7.8f)
            curveTo(18.6f, 6.2f, 17.8f, 5.4f, 16.2f, 5.1f)
            curveTo(17.8f, 4.8f, 18.6f, 4.0f, 18.9f, 2.4f)
            close()
        }
    }.build()
}
