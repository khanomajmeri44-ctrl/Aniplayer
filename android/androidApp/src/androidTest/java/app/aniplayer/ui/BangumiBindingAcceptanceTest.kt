package app.aniplayer.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import app.aniplayer.bangumi.PendingBangumiLogin
import app.aniplayer.shared.AniPlayerClient
import app.aniplayer.shared.model.User
import app.aniplayer.shared.network.InMemorySecureCookieStore
import app.aniplayer.ui.screens.AccountBinding
import app.aniplayer.ui.screens.BangumiAccountCard
import app.aniplayer.ui.theme.AniPlayerTheme
import kotlinx.coroutines.runBlocking
import org.junit.*

/** Isolated loopback API. No real browser session, user or upstream service is involved. */
class BangumiBindingAcceptanceTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var fixture: PlayerCommentsFixture
    private lateinit var client: AniPlayerClient

    @Before fun setup() {
        fixture = PlayerCommentsFixture()
        client = AniPlayerClient(fixture.url, InMemorySecureCookieStore(), CommentsFixturePlayer(), allowInsecureHttp = true)
    }

    @After fun close() {
        client.close()
        fixture.close()
    }

    private fun await(text: String) {
        compose.waitUntil(15_000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }
    }

    @Test fun failedReadAndAccountReplacementNeverEnableStaleActions() {
        fixture.failSession = true
        var user by mutableStateOf(User(id = "qa", username = "first"))
        compose.setContent { AniPlayerTheme { BangumiAccountCard(client, user) } }
        await("重新读取绑定状态")
        compose.onNodeWithText("登录 Bangumi 账号").assertDoesNotExist()
        fixture.failSession = false
        compose.onNodeWithText("重新读取绑定状态").performClick()
        await("viewer-qa")
        compose.onNodeWithText("解绑").performClick()
        compose.onNodeWithText("解绑 Bangumi 账号").assertExists()
        fixture.owner = "second"
        compose.runOnIdle { user = User(id = "second", username = "next") }
        await("viewer-second")
        compose.onNodeWithText("解绑 Bangumi 账号").assertDoesNotExist()
        compose.onNodeWithText("viewer-qa").assertDoesNotExist()
        Assert.assertTrue(fixture.mutations.isEmpty())
        Assert.assertEquals(listOf("qa", "qa", "second"), fixture.owners.toList())
    }

    @Test fun mutationsRespectTheResponseAndReportAnUnconfirmedLogin() = runBlocking {
        fixture.bound = false
        val binding = AccountBinding(client, fixture.owner)
        val login = PendingBangumiLogin("chii_auth=synthetic", "local test")
        binding.read()
        fixture.failMutation = true
        binding.bind(login)
        Assert.assertTrue(binding.retry)
        Assert.assertEquals(false, binding.state?.bound)
        Assert.assertFalse(binding.message.contains("成功"))
        fixture.failMutation = false
        fixture.verified = false
        binding.read()
        binding.bind(login)
        Assert.assertEquals(false, binding.state?.verified)
        Assert.assertTrue(binding.message.contains("未能验证"))
        Assert.assertEquals(true, binding.state?.bound)
        fixture.owner = "replaced"
        binding.unbind()
        Assert.assertTrue(binding.retry)
        Assert.assertTrue(fixture.bound)
        fixture.owner = "qa"
        binding.read()
        binding.unbind()
        Assert.assertFalse(binding.retry)
        Assert.assertEquals(false, binding.state?.bound)
        Assert.assertEquals(listOf("POST", "DELETE"), fixture.mutations.toList())
        Assert.assertTrue(fixture.owners.all { it == "qa" })
    }
}
