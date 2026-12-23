package app.aniplayer.ui

import app.aniplayer.ui.theme.GlassMaterial
import app.aniplayer.ui.theme.LIQUID_GLASS_AGSL
import app.aniplayer.ui.theme.resolveLiquidGlassOptics
import org.junit.Assert.assertTrue
import org.junit.Test

/** 锁定 Apple 风格光学液态玻璃参数边界：清透低模糊 + 强边缘折射 + RGB 棱镜色散，杜绝回退为厚重毛玻璃。 */
class LiquidGlassOpticsTest {

    @Test
    fun opticalClarityBeatsHeavyFrostedBlur() {
        val clearLight = resolveLiquidGlassOptics(GlassMaterial.Clear, dark = false)
        val clearDark = resolveLiquidGlassOptics(GlassMaterial.Clear, dark = true)
        val regularLight = resolveLiquidGlassOptics(GlassMaterial.Regular, dark = false)
        val regularDark = resolveLiquidGlassOptics(GlassMaterial.Regular, dark = true)

        assertTrue("Clear blur must stay crystal-clear (<= 2dp)", clearLight.blurDp <= 2.0f)
        assertTrue("Regular blur must stay optical-clear (<= 3dp, not frosted fog)", regularLight.blurDp <= 3.0f)
        assertTrue("Clear edge refraction must be visible (>= 12dp)", clearLight.refractDp >= 12.0f)
        assertTrue("Regular edge refraction must be visible (>= 10dp)", regularLight.refractDp >= 10.0f)
        assertTrue("Prismatic RGB dispersion must be enabled on curved bevels", clearLight.dispersionDp > 1.0f && regularLight.dispersionDp > 1.0f)
        assertTrue("Sampled tint veil must stay sheer (<= 0.16 light, <= 0.25 dark)", clearLight.sampledTintAlpha <= 0.16f && clearDark.sampledTintAlpha <= 0.25f)
        assertTrue("Regular sampled tint veil must stay sheer", regularLight.sampledTintAlpha <= 0.20f && regularDark.sampledTintAlpha <= 0.25f)
    }

    @Test
    fun agslShaderContainsOpticalUniformsAndPrismaticSampling() {
        listOf("uSize", "uRadii", "uBevel", "uRefract", "uDispersion", "uMargin", "uDark", "uBottomEdgeOnly").forEach { uniform ->
            assertTrue("Missing AGSL uniform $uniform", LIQUID_GLASS_AGSL.contains("uniform") && LIQUID_GLASS_AGSL.contains(uniform))
        }
        assertTrue("AGSL must perform separate R/G/B dispersion sampling", LIQUID_GLASS_AGSL.contains("uvR") && LIQUID_GLASS_AGSL.contains("uvB"))
    }
}
