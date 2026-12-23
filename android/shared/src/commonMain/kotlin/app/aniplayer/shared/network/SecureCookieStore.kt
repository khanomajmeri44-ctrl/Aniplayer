package app.aniplayer.shared.network

interface SecureCookieStore {
    fun read(host: String): String?
    fun write(host: String, value: String?)
}

class InMemorySecureCookieStore : SecureCookieStore {
    private val values = mutableMapOf<String, String>()

    override fun read(host: String): String? = values[host]

    override fun write(host: String, value: String?) {
        if (value == null) values.remove(host) else values[host] = value
    }
}

fun interface EpochClock {
    fun nowMillis(): Long
}

object SystemEpochClock : EpochClock {
    override fun nowMillis(): Long = platformEpochMillis()
}

internal expect fun platformEpochMillis(): Long
