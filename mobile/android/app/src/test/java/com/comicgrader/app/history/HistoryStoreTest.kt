package com.comicgrader.app.history

import kotlinx.serialization.json.Json
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

/**
 * Ticket 10: every scan attempt writes exactly one row, including failed and
 * blocked attempts. Retries of the same record ID never duplicate the row.
 */
class HistoryStoreTest {

    @get:Rule
    val tmp = TemporaryFolder()

    @Test
    fun everyAttemptWritesExactlyOneRow() {
        val ticks = longArrayOf(1000)
        val store = HistoryStore(clock = { ticks[0]++ })
        // One success, one failure, one blocked attempt: three attempts, three rows.
        store.record(recordId = "rec-1", planName = "raw_premium_v1", outcome = ScanOutcome.DELIVERED, gradeStr = "9.2")
        store.record(recordId = "rec-2", planName = "raw_premium_v1", outcome = ScanOutcome.FAILED)
        store.record(recordId = "rec-3", planName = "slab_v1", outcome = ScanOutcome.BLOCKED)
        assertEquals(3, store.count())
    }

    @Test
    fun retryOfSameRecordIdDoesNotDuplicateRow() {
        val store = HistoryStore(clock = { 1 })
        store.record(recordId = "rec-1", planName = "raw_premium_v1", outcome = ScanOutcome.FAILED)
        store.record(recordId = "rec-1", planName = "raw_premium_v1", outcome = ScanOutcome.DELIVERED, gradeStr = "8.0")
        assertEquals(1, store.count())
        val row = store.records().single()
        assertEquals(ScanOutcome.DELIVERED, row.outcome)
        assertEquals("8.0", row.gradeStr)
    }

    @Test
    fun failedAndBlockedRowsCarryNoGrade() {
        val store = HistoryStore(clock = { 1 })
        store.record(recordId = "r-f", planName = "raw_premium_v1", outcome = ScanOutcome.FAILED)
        store.record(recordId = "r-b", planName = "slab_v1", outcome = ScanOutcome.BLOCKED)
        assertTrue(store.records().all { it.gradeStr == null })
    }

    @Test
    fun deliveredRowRequiresGrade() {
        val store = HistoryStore()
        assertFailsWith<IllegalArgumentException> {
            store.record(recordId = "r-d", planName = "raw_premium_v1", outcome = ScanOutcome.DELIVERED)
        }
    }

    @Test
    fun recordsListedNewestFirst() {
        val store = HistoryStore(clock = { 1 })
        store.record(recordId = "old", planName = "slab_v1", outcome = ScanOutcome.FAILED, timestampEpochMs = 1000)
        store.record(recordId = "new", planName = "slab_v1", outcome = ScanOutcome.DELIVERED, gradeStr = "9.0", timestampEpochMs = 2000)
        assertEquals(listOf("new", "old"), store.records().map { it.recordId })
    }

    @Test
    fun fileBackedStoreSurvivesRelaunch() {
        val f = tmp.root.resolve("history.json")
        val first = HistoryStore.fromFile(f).also {
            it.record(recordId = "rec-1", planName = "raw_premium_v1", outcome = ScanOutcome.DELIVERED, gradeStr = "7.5")
            it.record(recordId = "rec-2", planName = "slab_v1", outcome = ScanOutcome.BLOCKED)
        }
        assertEquals(2, first.count())
        val reopened = HistoryStore.fromFile(f)
        assertEquals(2, reopened.count())
        val reloaded = reopened.records().first { it.recordId == "rec-1" }
        assertEquals("7.5", reloaded.gradeStr)
        assertEquals("raw_premium_v1", reloaded.planName)
    }

    @Test
    fun persistedFileIsReadableJson() {
        val f = tmp.root.resolve("history.json")
        HistoryStore(backingFile = f).record(
            recordId = "rec-1", planName = "slab_v1", outcome = ScanOutcome.FAILED,
        )
        val parsed = Json.parseToJsonElement(f.readText()).toString()
        assertTrue(parsed.contains("\"outcome\":\"FAILED\""))
        assertTrue(parsed.contains("\"planName\":\"slab_v1\""))
    }
}
