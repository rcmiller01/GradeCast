package com.comicgrader.app.ui.config

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.comicgrader.app.config.ConfigRepository
import com.comicgrader.app.config.ConfigState
import com.comicgrader.app.network.comicGraderJsonPretty
import kotlinx.coroutines.flow.StateFlow

// Hidden debug screen (ticket 02): dumps the fetched server config JSON for
// eyeball verification against the running backend. Reached by long-pressing
// the Settings toolbar item in debug builds only.
@Composable
fun ConfigDebugScreen(
    stateFlow: StateFlow<ConfigState>,
    onRefresh: () -> Unit,
    onOpenJobProgress: () -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val state by stateFlow.collectAsState()
    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text("Server config", style = MaterialTheme.typography.titleLarge)
        Button(onClick = onRefresh) {
            Text("Refresh")
        }
        // Ticket 08 debug affordance: job submit + progress polling demo.
        Button(onClick = onOpenJobProgress) {
            Text("Job progress demo")
        }
        when (val s = state) {
            is ConfigState.Loading -> Text("Loading...")
            is ConfigState.Error -> {
                Text("Fetch FAILED for ${s.failedEndpoint}", color = MaterialTheme.colorScheme.error)
                Text(s.cause.message ?: s.cause.javaClass.simpleName)
                Text("No defaults are served when config cannot be fetched.")
            }
            is ConfigState.Ready -> {
                Text(slotPlansJson(s))
                Text(thresholdsJson(s))
                Text(guideStringsJson(s))
            }
        }
    }
}

// Re-serialized from the parsed models so what the app would actually use is
// what gets dumped, not a passthrough of raw bytes.
private fun slotPlansJson(state: ConfigState.Ready): String =
    comicGraderJsonPretty.encodeToString(
        com.comicgrader.app.network.SlotPlansResponse.serializer(),
        state.slotPlans,
    )

private fun thresholdsJson(state: ConfigState.Ready): String =
    comicGraderJsonPretty.encodeToString(
        com.comicgrader.app.network.QualityThresholdsResponse.serializer(),
        state.qualityThresholds,
    )

private fun guideStringsJson(state: ConfigState.Ready): String =
    comicGraderJsonPretty.encodeToString(
        com.comicgrader.app.network.GuideStringsCatalog.serializer(),
        state.guideStrings,
    )
