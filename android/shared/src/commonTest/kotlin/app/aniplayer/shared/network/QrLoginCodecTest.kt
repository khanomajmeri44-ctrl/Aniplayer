package app.aniplayer.shared.network

import app.aniplayer.shared.model.AniPlayerException
import app.aniplayer.shared.model.QrCredentials
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith

class QrLoginCodecTest {
    private val credentials = QrCredentials(
        ticket = "ticket_1234567890abcd",
        secret = "secret_1234567890abcdef1234567890abcdef",
    )

    @Test
    fun buildsWebCompatiblePayload() {
        val payload = QrLoginCodec.build(credentials, "http://10.0.2.2:7894/")
        assertEquals(
            "http://10.0.2.2:7894/qr-login#type=ab-monitor-login&v=1" +
                "&ticket=ticket_1234567890abcd&secret=secret_1234567890abcdef1234567890abcdef",
            payload,
        )
    }

    @Test
    fun parsesRoundTripAcrossHostAliases() {
        val webStyle = "https://bangumi.aniplayer.example/qr-login" +
            "#type=ab-monitor-login&v=1&ticket=ticket_1234567890abcd" +
            "&secret=secret_1234567890abcdef1234567890abcdef"
        val parsed = QrLoginCodec.parse(webStyle)
        assertEquals(credentials.ticket, parsed.ticket)
        assertEquals(credentials.secret, parsed.secret)
    }

    @Test
    fun rejectsWrongKindOrShortSecret() {
        val wrongKind = "http://x.local/qr-login#type=other&v=1" +
            "&ticket=ticket_1234567890abcd&secret=secret_1234567890abcdef1234567890abcdef"
        assertFailsWith<AniPlayerException.InvalidResponse> { QrLoginCodec.parse(wrongKind) }

        val shortSecret = "http://x.local/qr-login#type=ab-monitor-login&v=1" +
            "&ticket=ticket_1234567890abcd&secret=short"
        assertFailsWith<AniPlayerException.InvalidResponse> { QrLoginCodec.parse(shortSecret) }

        val notUrl = "random text"
        assertFailsWith<AniPlayerException.InvalidResponse> { QrLoginCodec.parse(notUrl) }
    }
}
