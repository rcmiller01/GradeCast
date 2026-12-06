package com.comicgrader.app.collection.sync

import com.comicgrader.app.collection.CollectionItem
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import org.junit.Test

/**
 * One-time migration of the phone's old local collection (plan section 6c). Pure matching logic:
 * written before the implementation. A local record is matched to a server row, uploaded once, or
 * sent to a review list; nothing is silently merged on a title alone.
 */
class LocalCollectionMigratorTest {
    private fun local(
        id: String, comicId: String = id, title: String? = "Amazing Spider-Man", issue: String? = "129",
        publisher: String? = "Marvel", year: Int? = 1974, deletedAt: Long? = null, grade: String = "8.0",
    ) = CollectionItem(
        id = id, comicId = comicId, gradeStr = grade, provenanceDisplay = "Graded", totalDeduction = 1.0,
        owned = true, acceptedAtEpochMs = 1_000, title = title, issueNumber = issue, publisher = publisher,
        year = year, deletedAtEpochMs = deletedAt,
    )

    private fun server(
        id: String, job: String? = null, capture: String? = null, title: String = "Amazing Spider-Man",
        issue: String? = "129", publisher: String? = "Marvel", year: Int? = 1974,
    ) = SyncedItem(
        id = id, title = title, issueNumber = issue, publisher = publisher, year = year, jobId = job,
        captureSubmissionId = capture, changeSeq = 1,
    )

    @Test
    fun aMatchingJobIdIsMatchedAutomatically() {
        val plan = LocalCollectionMigrator.plan(listOf(local("l1", comicId = "job-9")), listOf(server("s1", job = "job-9")))
        assertEquals(mapOf("l1" to "s1"), plan.matched)
        assertTrue(plan.upload.isEmpty() && plan.review.isEmpty())
    }

    @Test
    fun aMatchingCaptureSubmissionIdIsMatchedAutomatically() {
        val plan = LocalCollectionMigrator.plan(listOf(local("l1", comicId = "cap-3")), listOf(server("s1", capture = "cap-3")))
        assertEquals(mapOf("l1" to "s1"), plan.matched)
    }

    @Test
    fun aTitleOnlyMatchGoesToReviewNotMerged() {
        val plan = LocalCollectionMigrator.plan(listOf(local("l1", comicId = "x")), listOf(server("s1", job = "other")))
        assertTrue(plan.matched.isEmpty())
        assertEquals(listOf("l1"), plan.review.map { it.localId })
        assertEquals(listOf("s1"), plan.review.single().candidateServerIds)
        assertTrue(plan.upload.isEmpty())
    }

    @Test
    fun aRecordWithNoCandidateIsUploadedOnce() {
        val plan = LocalCollectionMigrator.plan(
            listOf(local("l1", comicId = "x", title = "Batman", issue = "423")),
            listOf(server("s1", job = "other")),
        )
        assertEquals(listOf("l1"), plan.upload.map { it.localId })
        assertTrue(plan.matched.isEmpty() && plan.review.isEmpty())
    }

    @Test
    fun theUploadIdIsDeterministicSoARerunCannotDuplicate() {
        val a = LocalCollectionMigrator.plan(listOf(local("l1", comicId = "x", title = "Batman")), emptyList()).upload.single()
        val b = LocalCollectionMigrator.plan(listOf(local("l1", comicId = "x", title = "Batman")), emptyList()).upload.single()
        assertEquals(a.serverId, b.serverId)
        val other = LocalCollectionMigrator.plan(listOf(local("l2", comicId = "y", title = "Batman")), emptyList()).upload.single()
        assertTrue(a.serverId != other.serverId)
    }

    @Test
    fun aRecordWithNoIdentityAtAllIsUploadedNotReviewed() {
        val plan = LocalCollectionMigrator.plan(listOf(local("l1", comicId = "x", title = null, issue = null, publisher = null, year = null)), listOf(server("s1")))
        assertEquals(listOf("l1"), plan.upload.map { it.localId })
    }

    @Test
    fun deletedLocalRecordsKeepTheirOriginalDeleteDate() {
        val plan = LocalCollectionMigrator.plan(listOf(local("l1", comicId = "job-9", deletedAt = 5_000L)), listOf(server("s1", job = "job-9")))
        assertEquals(mapOf("s1" to 5_000L), plan.deleteDates)
    }

    @Test
    fun deletedUnmatchedRecordsAreUploadedAsDeleted() {
        val plan = LocalCollectionMigrator.plan(listOf(local("l1", comicId = "x", title = "Batman", deletedAt = 7_000L)), emptyList())
        assertEquals(7_000L, plan.upload.single().deletedAtEpochMs)
    }

    @Test
    fun theCountsAlwaysReconcile() {
        val locals = listOf(
            local("m", comicId = "job-1"), local("r", comicId = "r"), local("u", comicId = "u", title = "Batman", issue = "9"),
            local("m2", comicId = "job-2", deletedAt = 3L),
        )
        val servers = listOf(server("s1", job = "job-1"), server("s2", job = "job-2"), server("sr", job = "zzz"))
        val plan = LocalCollectionMigrator.plan(locals, servers)
        assertEquals(locals.size, plan.matched.size + plan.upload.size + plan.review.size)
        assertTrue(plan.reconciles(locals.size))
    }

    @Test
    fun twoLocalRecordsNeverClaimTheSameServerRow() {
        val plan = LocalCollectionMigrator.plan(
            listOf(local("l1", comicId = "job-9"), local("l2", comicId = "job-9")),
            listOf(server("s1", job = "job-9")),
        )
        assertEquals(1, plan.matched.size)
        assertEquals(1, plan.review.size + plan.upload.size)
    }

    @Test
    fun runningThePlanTwiceGivesTheSameAnswer() {
        val locals = listOf(local("l1", comicId = "job-9"), local("l2", comicId = "q", title = "Batman"))
        val servers = listOf(server("s1", job = "job-9"))
        assertEquals(LocalCollectionMigrator.plan(locals, servers), LocalCollectionMigrator.plan(locals, servers))
    }
}
