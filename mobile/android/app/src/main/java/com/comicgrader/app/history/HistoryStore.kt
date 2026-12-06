package com.comicgrader.app.history

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.io.File

/**
 * Local, Room-free History store for v1 (record-only per PRD scope): a
 * thread-safe in-memory map with simple file persistence (JSON array),
 * following the CollectionStore pattern from ticket 09.
 *
 * Exactly one row exists per scan attempt. Rows are keyed by record ID using
 * the idempotency record convention, so a retry of the same logical submission
 * updates its row instead of appending a duplicate. Every attempt is recorded,
 * including FAILED and BLOCKED ones.
 */
class HistoryStore(
    private val backingFile: File? = null,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val json = Json { prettyPrint = false; ignoreUnknownKeys = true }
    private val records = LinkedHashMap<String, HistoryRecord>()
    private val _updates = MutableStateFlow<List<HistoryRecord>>(emptyList())
    val updates: StateFlow<List<HistoryRecord>> = _updates.asStateFlow()

    init {
        backingFile?.let { f ->
            runCatching {
                if (f.exists()) {
                    json.decodeFromString<List<HistoryRecord>>(f.readText()).forEach {
                        records[it.recordId] = it
                    }
                }
            }
        }
        _updates.value = records()
    }

    /**
     * Records exactly one row for the attempt identified by [recordId].
     * Re-recording the same record ID replaces that row (idempotent), never
     * adds a second one.
     */
    @Synchronized
    fun record(
        recordId: String,
        planName: String,
        outcome: ScanOutcome,
        gradeStr: String? = null,
        timestampEpochMs: Long = clock(),
    ): HistoryRecord {
        val row = HistoryRecord(
            recordId = recordId,
            timestampEpochMs = timestampEpochMs,
            planName = planName,
            outcome = outcome,
            gradeStr = gradeStr,
        )
        records[row.recordId] = row
        persist()
        _updates.value = records()
        return row
    }

    /** Newest first, as History displays. */
    @Synchronized
    fun records(): List<HistoryRecord> = records.values.sortedByDescending { it.timestampEpochMs }

    @Synchronized
    fun count(): Int = records.size

    private fun persist() {
        val f = backingFile ?: return
        runCatching {
            f.parentFile?.mkdirs()
            f.writeText(json.encodeToString(records.values.toList()))
        }
    }

    companion object {
        /** App-scoped store backed by the app's files directory. */
        private val applicationStores = mutableMapOf<String, HistoryStore>()

        @Synchronized
        fun fromContext(context: Context): HistoryStore {
            val file = File(context.applicationContext.filesDir, "history/history.json").canonicalFile
            return applicationStores.getOrPut(file.path) { HistoryStore(backingFile = file) }
        }

        /** Test factory backed by an arbitrary file (tmp directory). */
        fun fromFile(file: File): HistoryStore = HistoryStore(backingFile = file)
    }
}
