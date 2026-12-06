package com.comicgrader.app.jobs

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
import java.util.UUID

private fun recordKey(recordName: String) = stringPreferencesKey("record_$recordName")

// Deliberately separate DataStore file from the identity store (ticket 08
// brief): idempotency record IDs are their own keyspace and must never share
// or collide with the install-uuid file.
private val Context.submissionDataStore: DataStore<Preferences> by preferencesDataStore(
    name = "submission_records"
)

/**
 * Owns the durable local record IDs used as grade-submission idempotency keys.
 * A record ID is generated once, persisted immediately, and returned unchanged
 * forever after, so retries of the same logical submission (same record) always
 * carry the same key, including across process restarts.
 */
class SubmissionRecordStore(private val dataStore: DataStore<Preferences>) {

    /**
     * Returns the stable idempotency key for [recordName], creating and
     * persisting it on first use. Same-store-same-name is always the same key.
     */
    suspend fun getOrCreateRecordId(recordName: String): String {
        val key = recordKey(recordName)
        dataStore.data.first()[key]?.let { return it }
        val fresh = UUID.randomUUID().toString()
        var winner = fresh
        dataStore.edit { prefs ->
            val existing = prefs[key]
            // Another writer may have won the race; keep whichever landed first.
            winner = existing ?: fresh
            if (existing == null) prefs[key] = fresh
        }
        return winner
    }

    companion object {
        /** App-scoped store backed by the singleton context DataStore. */
        fun fromContext(context: Context): SubmissionRecordStore =
            SubmissionRecordStore(context.applicationContext.submissionDataStore)

        /** Test factory backed by an arbitrary file (tmp directory). */
        fun fromFile(
            file: File,
            scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
        ): SubmissionRecordStore =
            SubmissionRecordStore(
                PreferenceDataStoreFactory.create(scope = scope, produceFile = { file })
            )
    }
}
