package com.comicgrader.app.config

import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.GuideStringsCatalog
import com.comicgrader.app.network.QualityThresholdsResponse
import com.comicgrader.app.network.SlotPlansResponse
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.isActive

// Server-driven config bootstrap. Fetches all three config endpoints at app
// start and caches the result in memory. There are NO defaults: if any fetch
// fails the state is Error and callers must surface it. Nothing about slot
// plans, thresholds, or guide copy is compiled in (mobile/CLAUDE.md).
sealed interface ConfigState {
    data object Loading : ConfigState
    data class Ready(
        val slotPlans: SlotPlansResponse,
        val qualityThresholds: QualityThresholdsResponse,
        val guideStrings: GuideStringsCatalog,
    ) : ConfigState

    // Carries which fetch failed and why. Never silently falls back.
    data class Error(val failedEndpoint: String, val cause: Throwable) : ConfigState
}

class ConfigRepository(
    private val api: ComicGraderApi,
    private val refreshTimeoutMillis: Long = 30_000,
) {

    init { require(refreshTimeoutMillis > 0) }
    private val refreshLock = Mutex()

    private val _state = MutableStateFlow<ConfigState>(ConfigState.Loading)
    val state: StateFlow<ConfigState> = _state.asStateFlow()

    /**
     * Refreshes all three endpoints. Any failure puts the whole repository in
     * [ConfigState.Error]; partial success is never presented as ready.
     */
    suspend fun refresh() {
        // Lifecycle and Retry may overlap. Join the existing observable state,
        // never queue a second refresh or let an older response win a race.
        if (!refreshLock.tryLock()) return
        val previous = _state.value
        _state.value = ConfigState.Loading
        var endpoint = "grading-pipeline/slot-plans"
        try {
            withTimeout(refreshTimeoutMillis) {
                val plans = api.slotPlans()
                endpoint = "quality/thresholds"
                val thresholds = api.qualityThresholds()
                endpoint = "grading-pipeline/guide-strings"
                val guides = api.guideStrings()
                _state.value = ConfigState.Ready(plans, thresholds, guides)
            }
        } catch (t: TimeoutCancellationException) {
            if (!currentCoroutineContext().isActive) {
                _state.value = previous
                throw t
            }
            _state.value = ConfigState.Error(endpoint, t)
        } catch (t: CancellationException) {
            // A cancelled owner is not a network failure or an endless spinner.
            _state.value = previous
            throw t
        } catch (t: Exception) {
            _state.value = ConfigState.Error(endpoint, t)
        } finally {
            refreshLock.unlock()
        }
    }
}
