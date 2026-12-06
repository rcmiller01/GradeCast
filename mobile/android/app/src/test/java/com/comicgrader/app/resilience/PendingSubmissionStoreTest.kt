package com.comicgrader.app.resilience

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * The persistent "not yet submitted" state survives app relaunch (process
 * death) and clears on success. ADR Decision 11. One DataStore instance per
 * physical file; relaunch = new store over a byte-identical copy.
 */
class PendingSubmissionStoreTest {

    @get:Rule
    val tmp = TemporaryFolder()

    @Test
    fun `state persists across store recreation from the same file`() = runTest {
        val original = tmp.newFile("pending.preferences_pb")
        val store = PendingSubmissionStore.fromFile(original)
        store.markNotYetSubmitted("scan_a")
        store.markNotYetSubmitted("scan_b")

        // Simulate relaunch: brand-new store over a byte-identical copy.
        val copy = tmp.newFile("pending_copy.preferences_pb")
        original.copyTo(copy, overwrite = true)
        val relaunched = PendingSubmissionStore.fromFile(copy)

        assertEquals(PendingSubmissionState.NotYetSubmitted, relaunched.stateOf("scan_a"))
        assertEquals(PendingSubmissionState.NotYetSubmitted, relaunched.stateOf("scan_b"))
    }

    @Test
    fun `clears on success and stays cleared after relaunch`() = runTest {
        val original = tmp.newFile("pending.preferences_pb")
        val store = PendingSubmissionStore.fromFile(original)
        store.markNotYetSubmitted("scan_c")
        store.markSubmitted("scan_c")

        val copy = tmp.newFile("pending_copy2.preferences_pb")
        original.copyTo(copy, overwrite = true)

        assertEquals(
            PendingSubmissionState.Submitted,
            PendingSubmissionStore.fromFile(copy).stateOf("scan_c"),
        )
    }

    @Test
    fun `unknown record defaults to submitted so the UI stays quiet`() = runTest {
        val store = PendingSubmissionStore.fromFile(tmp.newFile("pending.preferences_pb"))
        assertEquals(PendingSubmissionState.Submitted, store.stateOf("never_seen"))
    }
}
