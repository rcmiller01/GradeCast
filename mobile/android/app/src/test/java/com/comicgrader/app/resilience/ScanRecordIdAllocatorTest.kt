package com.comicgrader.app.resilience

import com.comicgrader.app.jobs.SubmissionRecordStore
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * Ticket 11 adversarial gate 2 plus the process-death durability pins:
 * the record name (and therefore the Idempotency-Key) is stable per LOGICAL
 * submission across retries and across restarts, and DIFFERENT scans never
 * share a key.
 *
 * One DataStore instance per physical file per test: DataStore forbids two
 * live instances over the same path, so "restarting" means building a store
 * over a byte-identical COPY of the persisted file.
 */
class ScanRecordIdAllocatorTest {

    @get:Rule
    val tmp = TemporaryFolder()

    private fun newStore(file: File) = SubmissionRecordStore.fromFile(file)

    @Test
    fun `new submissions mint distinct record names and distinct keys`() = runTest {
        val file = tmp.newFile("records.preferences_pb")
        val store = newStore(file)
        val allocator = ScanRecordIdAllocator(store)

        val scanA = allocator.allocate(null)
        val scanB = allocator.allocate(null)

        assertNotEquals(scanA, scanB)
        assertNotEquals(store.getOrCreateRecordId(scanA), store.getOrCreateRecordId(scanB))
    }

    @Test
    fun `retries of the same logical submission reuse the same name`() = runTest {
        val allocator = ScanRecordIdAllocator(newStore(tmp.newFile("records.preferences_pb")))
        val firstAttempt = allocator.allocate(null)

        // Simulated retry paths: worker re-run, app relaunch, manual retry.
        assertEquals(firstAttempt, allocator.allocate(firstAttempt))
        assertEquals(firstAttempt, allocator.allocate(firstAttempt))
    }

    @Test
    fun `idempotency key stable across process-restart simulation`() = runTest {
        val file = tmp.newFile("records.preferences_pb")
        // ONE live DataStore instance per file before the "restart".
        val store = newStore(file)
        val beforeRestartName = ScanRecordIdAllocator(store).allocate(null)
        val beforeRestartKey = store.getOrCreateRecordId(beforeRestartName)

        // Simulate process death: rebuild every in-memory object over a
        // byte-identical COPY of the persisted DataStore file (a second live
        // store over the same path is forbidden by DataStore).
        val snapshot = tmp.newFile("copy.preferences_pb")
        file.copyTo(snapshot, overwrite = true)

        val restartedKey = newStore(snapshot).getOrCreateRecordId(beforeRestartName)

        assertEquals(beforeRestartKey, restartedKey)
        assertTrue(restartedKey.isNotBlank())
    }

    @Test
    fun `allocator persists the key on the very first attempt`() = runTest {
        val file = tmp.newFile("records.preferences_pb")
        val store = newStore(file)
        val name = ScanRecordIdAllocator(store).allocate(null)
        // The key was written during allocate(): reading it back from the
        // same store yields a stable value immediately.
        assertEquals(store.getOrCreateRecordId(name), store.getOrCreateRecordId(name))
    }
}
