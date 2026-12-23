package app.aniplayer.shared.store

import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.model.AuthState
import app.aniplayer.shared.model.CatalogItem
import app.aniplayer.shared.model.CatalogPayload
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.EpisodeMedia
import app.aniplayer.shared.model.OkResponse
import app.aniplayer.shared.model.SeriesEntry
import app.aniplayer.shared.model.TranscodeControl
import app.aniplayer.shared.model.TranscodeStart
import app.aniplayer.shared.model.TranscodeStatus
import app.aniplayer.shared.model.User
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.WatchProgress
import app.aniplayer.shared.model.WatchProgressPayload
import app.aniplayer.shared.model.WatchProgressSaved
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.repository.AuthRepository
import app.aniplayer.shared.repository.LibraryRepository
import app.aniplayer.shared.repository.PlaybackRepository
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs

@OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
class StoreStateTest {
    @Test
    fun detailLoadsProgressAndSwitchesInstallment() = runTest {
        val repository = DetailRepository()
        val store = DetailStore(repository, this, repository)

        store.load(7)
        runCurrent()
        val first = assertIs<DetailViewState.Content>(store.state.value)
        assertEquals(7, first.bangumiId)
        assertEquals(120.0, first.watchProgress.single().position)

        store.selectInstallment(SeriesEntry(id = 8, title = "第二季", season = 2))
        runCurrent()
        assertEquals(listOf(7, 8), repository.episodeRequests)
        assertEquals(8, assertIs<DetailViewState.Content>(store.state.value).bangumiId)
    }

    @Test
    fun canceledLibraryRequestCannotOverwriteTheLatestRefresh() = runTest {
        var calls = 0
        val repository = object : LibraryRepository {
            override suspend fun catalog(refresh: Boolean): CatalogPayload {
                calls += 1
                if (calls == 1) awaitCancellation()
                return CatalogPayload(items = listOf(CatalogItem(id = 2, title = "最新结果")))
            }

            override suspend fun episodes(bangumiId: Int) = EpisodeCatalog()
        }
        val store = LibraryStore(repository, this)

        store.refresh()
        runCurrent()
        store.refresh(true)
        runCurrent()

        val content = assertIs<LibraryViewState.Content>(store.state.value)
        assertEquals(2, content.items.single().id)
    }

    @Test
    fun disabledAccountIsRejectedAndItsSessionIsCleared() = runTest {
        var clears = 0
        val repository = object : AuthRepository {
            override suspend fun login(username: String, password: String) =
                AuthState(authenticated = true, user = User(id = "disabled", username = username, enabled = false))

            override suspend fun logout() = AuthState(authenticated = false)
            override suspend fun restoreSession() = AuthState(authenticated = false)
            override suspend fun clearSession() { clears += 1 }
        }
        val store = AuthStore(repository, this)

        store.login("viewer", "password")
        runCurrent()

        assertIs<AuthViewState.SignedOut>(store.state.value)
        assertEquals(1, clears)
    }

    private class DetailRepository : LibraryRepository, PlaybackRepository {
        val episodeRequests = mutableListOf<Int>()

        override suspend fun catalog(refresh: Boolean) = CatalogPayload()
        override suspend fun episodes(bangumiId: Int): EpisodeCatalog {
            episodeRequests += bangumiId
            return EpisodeCatalog(items = listOf(EpisodeMedia(episode = 1.0, playable = true)))
        }

        override suspend fun progress() = WatchProgressPayload(
            items = mapOf(
                "7:1:0" to WatchProgress(bangumiId = 7, episode = 1.0, file = 0, position = 120.0, duration = 1_200.0),
            ),
        )

        override suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = VideoMeta()
        override suspend fun saveProgress(update: WatchProgressUpdate) = WatchProgressSaved(item = WatchProgress())
        override suspend fun startTranscode(start: TranscodeStart) = TranscodeStatus()
        override suspend fun transcodeStatus(key: String, clientId: String) = TranscodeStatus()
        override suspend fun heartbeat(control: TranscodeControl) = TranscodeStatus()
        override suspend fun stopTranscode(control: TranscodeControl) = OkResponse()
        override fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = "https://bangumi.example/api/video"
        override fun absoluteUrl(value: String) = value

        override suspend fun subtitles(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = SubtitlesPayload()
        override fun subtitleVttUrl(bangumiId: Int, episode: Double, file: Int, subtitleId: String, offset: Double, sourceStartTime: Double, line: Int, size: Int, episodeKind: String): String = "api/subtitles/vtt?subtitle=$subtitleId"
    }
}
