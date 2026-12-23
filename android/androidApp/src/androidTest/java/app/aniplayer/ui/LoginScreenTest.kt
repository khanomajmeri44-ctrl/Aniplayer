package app.aniplayer.ui

import android.os.SystemClock
import android.view.View
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.test.platform.app.InstrumentationRegistry
import app.aniplayer.shared.platform.AndroidSecureCookieStore
import app.aniplayer.ui.screens.DetailContent
import app.aniplayer.ui.screens.LibraryContent
import app.aniplayer.ui.theme.AniPlayerTheme
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.SeriesEntry
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.store.DetailViewState
import app.aniplayer.shared.store.LibraryViewState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import okhttp3.HttpUrl.Companion.toHttpUrl

class LoginScreenTest {
    private val testContext = InstrumentationRegistry.getInstrumentation().targetContext
    private val testPlayer = app.aniplayer.playback.AndroidPlatformPlayer(testContext, AndroidSecureCookieStore(testContext))
    private val testClient = app.aniplayer.shared.AniPlayerClient(
        "http://10.0.2.2:7894/", AndroidSecureCookieStore(testContext), testPlayer, allowInsecureHttp = true,
    )

    @org.junit.After
    fun closeClient() { testClient.close() }

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun submitsServerAddressAndCredentials() {
        var submitted: Triple<String, String, String>? = null
        compose.setContent {
            AniPlayerTheme {
                LoginScreen(false, "http://10.0.2.2:7894/", "", null, onSubmit = { serverUrl, username, password, _ ->
                    submitted = Triple(serverUrl, username, password)
                })
            }
        }

        compose.onNodeWithTag("login-server").performTextClearance()
        compose.onNodeWithTag("login-server").performTextInput("http://10.220.110.30:17894/")
        compose.onNodeWithTag("login-username").performTextInput("viewer")
        compose.onNodeWithTag("login-password").performTextInput("not-rendered")
        // Raw editable input is intentionally available to the test API, while the
        // Password semantic tells Compose and accessibility services to obscure it.
        compose.onNodeWithTag("login-password")
            .assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.Password))
        compose.onNodeWithTag("login-submit").performScrollTo().performClick()

        assertEquals(Triple("http://10.220.110.30:17894/", "viewer", "not-rendered"), submitted)
    }

    @Test
    fun invalidServerAddressBlocksSubmissionWithErrorMessage() {
        var submitted: Triple<String, String, String>? = null
        compose.setContent {
            AniPlayerTheme {
                LoginScreen(false, "http://10.0.2.2:7894/", "", null, onSubmit = { serverUrl, username, password, _ ->
                    submitted = Triple(serverUrl, username, password)
                })
            }
        }

        compose.onNodeWithTag("login-server").performTextClearance()
        compose.onNodeWithTag("login-server").performTextInput("ftp://bad-host")
        compose.onNodeWithTag("login-username").performTextInput("viewer")
        compose.onNodeWithTag("login-password").performTextInput("not-rendered")
        compose.onNodeWithTag("login-submit").performScrollTo().performClick()

        assertEquals(null, submitted)
        compose.onNodeWithText("服务器地址需以 http:// 或 https:// 开头").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun submittingStateDisablesSubmitButton() {
        compose.setContent { AniPlayerTheme { LoginScreen(true, "http://10.0.2.2:7894/", "viewer", null, onSubmit = { _, _, _, _ -> }) } }
        compose.onNodeWithTag("login-submit").assertIsNotEnabled()
    }

    // Android can hand focus to the next text field, cancelling the IME hide.
    // Wait for stable *bounds* in either state before scrolling the new form.
    private fun awaitViewport(host: View): IntRange {
        var previous: IntRange? = null
        var changedAt = SystemClock.uptimeMillis()
        compose.waitUntil(5_000) {
            val viewport = compose.runOnUiThread {
                val insets = ViewCompat.getRootWindowInsets(host)
                    ?.getInsets(WindowInsetsCompat.Type.ime() or WindowInsetsCompat.Type.systemBars())
                insets?.let { it.top..(host.rootView.height - it.bottom) }
            }
            if (previous != viewport) {
                previous = viewport
                changedAt = SystemClock.uptimeMillis()
            }
            viewport != null && !viewport.isEmpty() && SystemClock.uptimeMillis() - changedAt >= 300
        }
        compose.waitForIdle()
        return checkNotNull(previous)
    }

    @Test
    fun emailLoginDisplaysServerFeedbackAndKeepsPasswordDraft() {
        lateinit var host: View
        compose.setContent {
            host = LocalView.current
            AniPlayerTheme {
                LoginScreen(
                    submitting = false,
                    initialServerUrl = "http://10.0.2.2:7894/",
                    initialUsername = "viewer",
                    error = null,
                    onSubmit = { _, _, _, _ -> },
                    onEmailCode = { _, _ -> },
                    onEmailLogin = { _, _, _ -> },
                    emailError = "发送失败，请稍后重试",
                )
            }
        }
        compose.onNodeWithTag("login-password").performTextInput("local-draft")
        compose.onNodeWithText("使用邮箱验证码登录").performScrollTo().performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("使用密码登录").fetchSemanticsNodes().isNotEmpty() }
        val visible = awaitViewport(host)
        val error = compose.onNodeWithText("发送失败，请稍后重试")
        error.performScrollTo().assertIsDisplayed()
        val bounds = error.fetchSemanticsNode().boundsInWindow
        assertTrue("Login error outside viewport: $bounds vs $visible", bounds.top >= visible.first &&
            bounds.bottom <= visible.last && bounds.height > 0f)
        compose.onNodeWithText("使用密码登录").performScrollTo().performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithTag("login-password").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithTag("login-password").assert(
            SemanticsMatcher.expectValue(SemanticsProperties.InputText, androidx.compose.ui.text.AnnotatedString("local-draft")),
        )
    }

    @Test
    fun libraryEmptyStateRefreshesWithForce() {
        var refresh: Boolean? = null
        compose.setContent {
            AniPlayerTheme {
                LibraryContent(LibraryViewState.Empty, testClient, { refresh = it }, {}, { _, _ -> })
            }
        }
        compose.onNodeWithText("片库里还没有番剧").assertIsDisplayed()
        compose.onNodeWithText("刷新").performClick()
        assertEquals(true, refresh)
    }

    @Test
    fun libraryPermissionStateRetriesWithoutForce() {
        var refresh: Boolean? = null
        compose.setContent {
            AniPlayerTheme {
                LibraryContent(
                    LibraryViewState.Error("权限不足，请联系管理员升级权限"),
                    testClient,
                    { refresh = it },
                    {},
                    { _, _ -> },
                )
            }
        }
        compose.onNodeWithText("权限不足，请联系管理员升级权限").assertIsDisplayed()
        compose.onNodeWithText("重试").performClick()
        assertEquals(false, refresh)
    }

    @Test
    fun libraryContentOpensSelectedSeries() {
        var opened = 0
        compose.setContent {
            AniPlayerTheme {
                LibraryContent(
                    LibraryViewState.Content(listOf(CatalogItem(id = 9, title = "测试番剧", status = "complete"))),
                    testClient,
                    {},
                    { opened = it },
                    { _, _ -> },
                )
            }
        }
        compose.onNodeWithText("测试番剧").performClick()
        assertEquals(9, opened)
    }

    @Test
    fun detailSelectsInstallmentAndPlayableEpisodeWithProgress() {
        val secondSeason = SeriesEntry(id = 12, title = "测试番剧 2", season = 2, label = "第 2 季")
        val episode = EpisodeMedia(episode = 3.0, status = "complete", name = "第三集", playable = true, file = 0)
        var installment: SeriesEntry? = null
        var selectedEpisode: EpisodeMedia? = null
        compose.setContent {
            AniPlayerTheme {
                DetailContent(
                    client = testClient,
                    state = DetailViewState.Content(
                        bangumiId = 11,
                        catalog = EpisodeCatalog(
                            seriesTitle = "测试系列",
                            seriesEntries = listOf(
                                SeriesEntry(id = 11, title = "测试番剧", season = 1, label = "第 1 季"),
                                secondSeason,
                            ),
                            items = listOf(episode),
                        ),
                        watchProgress = listOf(
                            WatchProgress(bangumiId = 11, episode = 3.0, file = 0, position = 120.0, duration = 1_200.0),
                        ),
                    ),
                    onBack = {},
                    onInstallment = { installment = it },
                    onEpisode = { selectedEpisode = it },
                )
            }
        }

        compose.onNodeWithText("第 2 季").performClick()
        assertEquals(secondSeason, installment)
        compose.onNodeWithText("已观看 02:00 / 20:00").assertIsDisplayed()
        compose.onNodeWithText("第三集", substring = true).performClick()
        assertEquals(episode, selectedEpisode)
    }

    @Test
    fun keystoreCookieJarRestoresOnlyAnEligibleSession() {
        val store = AndroidSecureCookieStore(InstrumentationRegistry.getInstrumentation().targetContext)
        val host = "10.0.2.2"
        try {
            val expiresAt = System.currentTimeMillis() + 60_000
            store.write(host, "signed-test-session\n$expiresAt\nfalse\n/")
            val cookie = store.loadForRequest("http://$host/api/video".toHttpUrl()).single()
            assertEquals("ab_monitor_session", cookie.name)
            assertEquals("signed-test-session", cookie.value)

            store.write(host, "signed-test-session\n$expiresAt\ntrue\n/")
            assertEquals(0, store.loadForRequest("http://$host/api/video".toHttpUrl()).size)
        } finally {
            store.write(host, null)
        }
    }
}
