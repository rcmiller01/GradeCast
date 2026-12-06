package com.comicgrader.app.ui.results

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import com.comicgrader.app.results.CaptureResult
import com.comicgrader.app.results.HistoryItem
import com.comicgrader.app.results.ResultClient
import com.comicgrader.app.results.ResultState
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** How often an open result is read again while its comic is being assessed, as on the web. */
private const val POLL_MS = 10_000L

/** Loads one comic's result, checks again while it is assessed, and shows it (alpha plan M4.2). */
@Composable
fun ResultHost(submissionId: String, client: ResultClient, onOpenWeb: (String) -> Unit, onBack: () -> Unit) {
    var result by remember(submissionId) { mutableStateOf<CaptureResult?>(null) }
    var error by remember(submissionId) { mutableStateOf<String?>(null) }
    var attempt by remember(submissionId) { mutableIntStateOf(0) }
    LaunchedEffect(submissionId, attempt) {
        while (true) {
            try {
                result = client.resultFor(submissionId)
                error = null
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                error = ResultClient.words(failure, "The result could not be loaded. Check the connection and try again.")
                return@LaunchedEffect
            }
            if (result?.state != ResultState.PROCESSING) return@LaunchedEffect
            delay(POLL_MS)
        }
    }
    ResultScreen(result = result, error = error, onOpenWeb = onOpenWeb, onRetry = { error = null; attempt++ }, onBack = onBack)
}

/** History, a page at a time, from the server (alpha plan M4.2, gap G2). */
@Composable
fun HistoryHost(client: ResultClient, onOpen: (String) -> Unit) {
    var items by remember { mutableStateOf<List<HistoryItem>>(emptyList()) }
    var cursor by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    suspend fun load(next: String?) {
        loading = true
        error = null
        try {
            val page = client.history(next)
            items = if (next == null) page.items else items + page.items.filter { new -> items.none { it.submissionId == new.submissionId } }
            cursor = page.nextCursor
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: Exception) {
            error = ResultClient.words(failure, "Your comics could not be loaded. Check the connection and try again.")
        } finally {
            loading = false
        }
    }

    LaunchedEffect(client) { load(null) }
    PastResultsScreen(
        items = items,
        hasMore = cursor != null,
        loading = loading,
        error = error,
        onOpen = onOpen,
        onMore = { scope.launch { load(cursor) } },
        onRetry = { scope.launch { load(if (items.isEmpty()) null else cursor) } },
    )
}
