package app.aniplayer.shared.store

import app.aniplayer.shared.model.User
import app.aniplayer.shared.model.userFacingMessage
import app.aniplayer.shared.repository.AuthRepository
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

sealed interface AuthViewState {
    data object Restoring : AuthViewState
    data class SignedOut(val message: String? = null, val initialized: Boolean = true) : AuthViewState
    data class Submitting(val username: String) : AuthViewState
    data class SignedIn(val user: User) : AuthViewState
}

class AuthStore(
    private val repository: AuthRepository,
    private val scope: CoroutineScope,
) {
    private val mutableState = MutableStateFlow<AuthViewState>(AuthViewState.Restoring)
    val state: StateFlow<AuthViewState> = mutableState.asStateFlow()
    private var operation: Job? = null

    fun restoreSession() = launchOperation {
        mutableState.value = AuthViewState.Restoring
        val result = repository.restoreSession()
        mutableState.value = result.user?.takeIf { result.authenticated && it.enabled }
            ?.let(AuthViewState::SignedIn)
            ?: AuthViewState.SignedOut(initialized = result.initialized)
    }

    fun login(username: String, password: String) = launchOperation {
        val normalized = username.trim()
        if (normalized.isBlank() || password.isBlank()) {
            mutableState.value = AuthViewState.SignedOut("请输入用户名和密码")
            return@launchOperation
        }
        mutableState.value = AuthViewState.Submitting(normalized)
        val result = repository.login(normalized, password)
        val user = result.user
        mutableState.value = if (result.authenticated && user != null && user.enabled) {
            AuthViewState.SignedIn(user)
        } else {
            repository.clearSession()
            AuthViewState.SignedOut("登录未成功，请检查账户状态", result.initialized)
        }
    }

    fun logout() = launchOperation {
        logoutNow()
    }

    suspend fun logoutNow() {
        runCatching { repository.logout() }
        repository.clearSession()
        mutableState.value = AuthViewState.SignedOut()
    }

    suspend fun handleUnauthorized() {
        repository.clearSession()
        mutableState.value = AuthViewState.SignedOut("登录已过期，请重新登录")
    }

    private fun launchOperation(block: suspend () -> Unit) {
        operation?.cancel()
        operation = scope.launch {
            try {
                block()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Throwable) {
                mutableState.value = AuthViewState.SignedOut(error.userFacingMessage())
            }
        }
    }
}
