package app.aniplayer.shared.repository

import app.aniplayer.shared.model.AuthState
import app.aniplayer.shared.model.CatalogPayload
import app.aniplayer.shared.model.EpisodeCatalog
import app.aniplayer.shared.model.OkResponse
import app.aniplayer.shared.model.SubtitlesPayload
import app.aniplayer.shared.model.TranscodeControl
import app.aniplayer.shared.model.TranscodeStart
import app.aniplayer.shared.model.TranscodeStatus
import app.aniplayer.shared.model.VideoMeta
import app.aniplayer.shared.model.WatchProgressPayload
import app.aniplayer.shared.model.WatchProgressSaved
import app.aniplayer.shared.model.WatchProgressUpdate
import app.aniplayer.shared.network.AniPlayerApi

interface AuthRepository {
    suspend fun login(username: String, password: String): AuthState
    suspend fun logout(): AuthState
    suspend fun restoreSession(): AuthState
    suspend fun clearSession()
}

interface LibraryRepository {
    suspend fun catalog(refresh: Boolean = false): CatalogPayload
    suspend fun episodes(bangumiId: Int): EpisodeCatalog
}

interface PlaybackRepository {
    suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String = "tv"): VideoMeta
    suspend fun selectedVideoMeta(bangumiId: Int, episode: Double, file: Int, sourceVersion: String, episodeKind: String = "tv"): VideoMeta =
        videoMeta(bangumiId, episode, file, episodeKind)
    suspend fun progress(): WatchProgressPayload
    suspend fun saveProgress(update: WatchProgressUpdate): WatchProgressSaved
    suspend fun startTranscode(start: TranscodeStart): TranscodeStatus
    suspend fun transcodeStatus(key: String, clientId: String): TranscodeStatus
    suspend fun heartbeat(control: TranscodeControl): TranscodeStatus
    suspend fun stopTranscode(control: TranscodeControl): OkResponse
    suspend fun subtitles(bangumiId: Int, episode: Double, file: Int, episodeKind: String = "tv"): SubtitlesPayload
    suspend fun selectedSubtitles(bangumiId: Int, episode: Double, file: Int, sourceVersion: String, episodeKind: String = "tv"): SubtitlesPayload =
        SubtitlesPayload()
    fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String = "tv"): String
    fun subtitleVttUrl(
        bangumiId: Int,
        episode: Double,
        file: Int,
        subtitleId: String,
        offset: Double,
        sourceStartTime: Double,
        line: Int,
        size: Int,
        episodeKind: String = "tv",
    ): String
    fun absoluteUrl(value: String): String
}

class ApiRepository(private val api: AniPlayerApi) : AuthRepository, LibraryRepository, PlaybackRepository {
    override suspend fun login(username: String, password: String) = api.login(username, password)
    override suspend fun logout() = api.logout()
    override suspend fun restoreSession() = api.authState()
    override suspend fun clearSession() = api.clearSession()
    override suspend fun catalog(refresh: Boolean) = api.catalog(refresh)
    override suspend fun episodes(bangumiId: Int) = api.episodes(bangumiId)
    override suspend fun videoMeta(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = api.videoMeta(bangumiId, episode, file, episodeKind)
    override suspend fun selectedVideoMeta(bangumiId: Int, episode: Double, file: Int, sourceVersion: String, episodeKind: String) =
        api.selectedVideoMeta(bangumiId, episode, file, sourceVersion, episodeKind)
    override suspend fun progress() = api.watchProgress()
    override suspend fun saveProgress(update: WatchProgressUpdate) = api.saveWatchProgress(update)
    override suspend fun startTranscode(start: TranscodeStart) = api.startTranscode(start)
    override suspend fun transcodeStatus(key: String, clientId: String) = api.transcodeStatus(key, clientId)
    override suspend fun heartbeat(control: TranscodeControl) = api.transcodeHeartbeat(control)
    override suspend fun stopTranscode(control: TranscodeControl) = api.stopTranscode(control)
    override suspend fun subtitles(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = api.subtitles(bangumiId, episode, file, episodeKind)
    override suspend fun selectedSubtitles(bangumiId: Int, episode: Double, file: Int, sourceVersion: String, episodeKind: String) =
        api.selectedSubtitles(bangumiId, episode, file, sourceVersion, episodeKind)
    override fun directVideoUrl(bangumiId: Int, episode: Double, file: Int, episodeKind: String) = api.directVideoUrl(bangumiId, episode, file, episodeKind)
    override fun subtitleVttUrl(
        bangumiId: Int,
        episode: Double,
        file: Int,
        subtitleId: String,
        offset: Double,
        sourceStartTime: Double,
        line: Int,
        size: Int,
        episodeKind: String,
    ) = api.subtitleVttUrl(bangumiId, episode, file, subtitleId, offset, sourceStartTime, line, size, episodeKind)
    override fun absoluteUrl(value: String) = api.absoluteUrl(value)
}
