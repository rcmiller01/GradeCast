package com.comicgrader.app.auth

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * What the phone keeps for the signed-in account is removed when it signs out or is deleted (alpha plan
 * M4.1): the photos, unsent scans, the collection copies, history and job records. The next account on
 * the phone starts clean. Device settings stay: theme, sort and the install id.
 */
class LocalAccountDataTest {
    @get:Rule
    val folder = TemporaryFolder()

    @Test
    fun `the account's files go and the device's settings stay`() {
        val files = folder.newFolder("files")
        val databases = mutableListOf<String>()
        var workCancelled = false
        fun touch(path: String) = File(files, path).apply { parentFile!!.mkdirs(); writeText("x") }
        val accountData = listOf("captures/front.jpg", "supplied_photos/a.jpg", "pending_uploads/r1.json",
            "capture_submission_links/l.json", "capture_sessions/s.json", "retake_plans_v1/p.json",
            "stock_camera_requests/q.json", "history/history.json", "telemetry/pending.jsonl", "collection.json",
            "ready_watch.json", "collection.json.pre_sync", "collection.json.bak",   // side copies go with their file
            // Folders no current code names, left by older builds (seen on Robert's Pixel, 13 Nov): anything
            // that is not a device setting goes.
            "recovery_stage/front.jpg", "capture_recovery_archive/a.json", "datastore/old_store.preferences_pb",
            "datastore/pending_submissions.preferences_pb", "datastore/submission_records.preferences_pb",
            "datastore/collection_sync_mode.preferences_pb").map(::touch)
        val deviceData = listOf("datastore/theme.preferences_pb", "datastore/collection_sort.preferences_pb",
            "datastore/identity.preferences_pb", "grade_scale.json").map(::touch)

        val removed = LocalAccountData(files, deleteDatabase = { databases += it; true }, cancelWork = { workCancelled = true }).wipe()

        accountData.forEach { assertFalse("$it should be gone", it.exists()) }
        deviceData.forEach { assertTrue("$it should stay", it.exists()) }
        assertEquals(listOf("collection_cache.db"), databases)
        assertTrue(workCancelled)                                   // no queued upload runs for an account that left
        assertTrue(removed >= accountData.size)                     // each removed file or folder is counted
    }

    // Robert, 13 Nov: "Keep the data on sign-out". Only deletion clears the phone; a different account signing
    // in clears the previous one's data first, so two accounts never mix on one phone.

    private fun phone(): Pair<File, LocalAccountData> {
        val files = folder.newFolder()
        File(files, "captures").mkdirs(); File(files, "captures/front.jpg").writeText("x")
        File(files, "datastore").mkdirs(); File(files, "datastore/theme.preferences_pb").writeText("x")
        return files to LocalAccountData(files, deleteDatabase = { true }, cancelWork = {})
    }

    @Test
    fun `the first account to sign in on a phone keeps what is there`() {
        val (files, data) = phone()
        assertFalse(data.claimFor("u1"))
        assertTrue(File(files, "captures/front.jpg").exists())
    }

    @Test
    fun `the same account signing in again keeps its data`() {
        val (files, data) = phone()
        data.claimFor("u1")
        assertFalse(data.claimFor("u1"))
        assertTrue(File(files, "captures/front.jpg").exists())
    }

    @Test
    fun `a different account signing in clears the previous account's data first`() {
        val (files, data) = phone()
        data.claimFor("u1")
        assertTrue(data.claimFor("u2"))
        assertFalse(File(files, "captures/front.jpg").exists())
        assertTrue(File(files, "datastore/theme.preferences_pb").exists())         // device settings stay
        assertFalse(data.claimFor("u2"))                                          // and it is u2's from now on
    }

    @Test
    fun `a phone signed in before the guard records its account at start, so a later account cannot take it over`() {
        val (files, data) = phone()
        data.adopt("u1")                        // at start, signed in as u1, nothing recorded yet
        data.adopt("u9")                        // adopting never replaces a recorded account
        assertTrue(data.claimFor("u2"))         // a different account then clears u1's data
        assertFalse(File(files, "captures/front.jpg").exists())
    }
}
