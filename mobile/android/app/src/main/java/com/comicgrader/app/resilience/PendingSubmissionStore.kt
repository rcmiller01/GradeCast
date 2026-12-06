package com.comicgrader.app.resilience

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.first
import java.io.File

private fun pendingKey(recordName: String) = stringPreferencesKey("pending_$recordName")

// WO-G P1-3: the backend job id for a submitted record, persisted alongside
// the pending-submission marker so polling survives process death.
private fun jobIdKey(recordName: String) = stringPreferencesKey("job_id_$recordName")

// Own DataStore file: pending-submission state is its own keyspace, separate
// from identity records and grade-submission record IDs.
private val Context.pendingSubmissionDataStore: DataStore<Preferences> by preferencesDataStore(
    name = "pending_submissions",
)

/** User-visible state of one logical submission. */
enum class PendingSubmissionState { NotYetSubmitted, Submitted }

/**
 * Persistent "not yet submitted" marker for a logical submission (ADR
 * Decision 11). Written as soon as submission work is enqueued, cleared only
 * on confirmed success, and read by the UI on every launch so a submission
 * stranded by a flaky connection survives app relaunch instead of vanishing.
 *
 * Backed by DataStore, so it persists across process death by construction.
 */
class PendingSubmissionStore(private val dataStore: DataStore<Preferences>) {

    suspend fun markNotYetSubmitted(recordName: String) {
        dataStore.edit { it[pendingKey(recordName)] = PendingSubmissionState.NotYetSubmitted.name }
    }

    /** Called only after the backend has accepted the job (2xx from /grade). */
    suspend fun markSubmitted(recordName: String) {
        dataStore.edit { it[pendingKey(recordName)] = PendingSubmissionState.Submitted.name }
    }

    suspend fun stateOf(recordName: String): PendingSubmissionState =
        dataStore.data.first()[pendingKey(recordName)]
            ?.let { runCatching { PendingSubmissionState.valueOf(it) }.getOrNull() }
            ?: PendingSubmissionState.Submitted

    /**
     * WO-G P1-3: persists the backend job id alongside the pending record so
     * polling can resume after process death without resubmitting /grade.
     */
    suspend fun recordJobId(recordName: String, jobId: String) {
        dataStore.edit { it[jobIdKey(recordName)] = jobId }
    }

    /** WO-H P1-3: the persisted job id for a record, or null when none yet. */
    suspend fun jobIdOf(recordName: String): String? =
        dataStore.data.first()[jobIdKey(recordName)]

    /**
     * WO-H P2 startup recovery: every record still marked NotYetSubmitted,
     * with its persisted job id when one exists, so launch can reattach
     * polling instead of leaving stranded submissions storage-only.
     */
    suspend fun pendingRecords(): List<Pair<String, String?>> {
        val prefs = dataStore.data.first()
        return prefs.asMap().entries.mapNotNull { (key, value) ->
            if (!key.name.startsWith("pending_") ||
                value !is String ||
                value != PendingSubmissionState.NotYetSubmitted.name
            ) {
                return@mapNotNull null
            }
            val name = key.name.removePrefix("pending_")
            name to prefs[jobIdKey(name)]
        }
    }

    companion object {
        fun fromContext(context: Context): PendingSubmissionStore =
            PendingSubmissionStore(context.applicationContext.pendingSubmissionDataStore)

        /** Test factory backed by an arbitrary file (tmp directory). */
        fun fromFile(
            file: File,
            scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
        ): PendingSubmissionStore =
            PendingSubmissionStore(
                PreferenceDataStoreFactory.create(scope = scope, produceFile = { file }),
            )
    }
}
