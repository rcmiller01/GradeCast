package com.comicgrader.app.collection

import java.time.ZoneId
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/** Recently deleted on the local collection: 30-day soft delete, restore, delete forever, sweep. */
class RecentlyDeletedStoreTest {

    @get:Rule
    val tmp = TemporaryFolder()

    private val day = 24L * 60 * 60 * 1000
    private var now = 1_800_000_000_000L

    private fun store(file: java.io.File? = null) = CollectionStore(backingFile = file, clock = { now }).apply {
        accept("hulk-181", "9.4", "Graded", 0.9, id = "a")
        accept("thor-337", "8.0", "Graded", 2.0, id = "b")
        accept("batman-404", "4.5", "Self-graded", 5.0, id = "c")
    }

    @Test
    fun deleteHidesTheComicFromTheCollectionButKeepsIt() {
        val s = store()
        assertEquals(listOf("a"), s.delete(listOf("a")))
        assertEquals(listOf("b", "c"), s.items().map { it.id })
        assertEquals(2, s.count())
        assertEquals(listOf("a"), s.deleted().map { it.id })
        assertEquals(now, s.deleted().single().deletedAtEpochMs)
    }

    @Test
    fun deleteIgnoresUnknownAndAlreadyDeletedIds() {
        val s = store()
        s.delete(listOf("a"))
        now += 1000
        assertEquals(listOf("b"), s.delete(listOf("a", "b", "nope")))
        assertEquals(now - 1000, s.deleted().first { it.id == "a" }.deletedAtEpochMs, "the first delete time must stand")
    }

    @Test
    fun restoreBringsBackAllDataAndTheOriginalAcceptedDate() {
        val s = store()
        val before = s.items().first { it.id == "a" }
        s.delete(listOf("a"))
        assertEquals(listOf("a"), s.restore(listOf("a")))
        val after = s.items().first { it.id == "a" }
        assertEquals(before, after)
        assertNull(after.deletedAtEpochMs)
        assertTrue(s.deleted().isEmpty())
    }

    @Test
    fun restoreIgnoresLiveAndUnknownComics() {
        val s = store()
        assertTrue(s.restore(listOf("a", "nope")).isEmpty())
    }

    @Test
    fun purgeErasesOnlyComicsAlreadyInRecentlyDeleted() {
        val s = store()
        s.delete(listOf("a"))
        assertEquals(1, s.purge(listOf("a", "b")))
        assertEquals(listOf("b", "c"), s.items().map { it.id }, "a live comic must survive a purge request")
        assertTrue(s.deleted().isEmpty())
    }

    @Test
    fun emptyErasesEveryDeletedComicAndNothingElse() {
        val s = store()
        s.delete(listOf("a", "b"))
        assertEquals(2, s.empty())
        assertEquals(listOf("c"), s.items().map { it.id })
        assertEquals(0, s.empty())
    }

    @Test
    fun sweepRemovesDayThirtyAndNeverDayTwentyNine() {
        val s = store()
        s.delete(listOf("a"))
        val deletedAt = now
        s.delete(listOf("b"))
        assertEquals(0, s.sweepExpired(now = deletedAt + 30 * day - 1))
        assertEquals(2, s.sweepExpired(now = deletedAt + 30 * day))
        assertEquals(listOf("c"), s.items().map { it.id })
        assertEquals(0, s.sweepExpired(now = deletedAt + 60 * day), "running it again is harmless")
    }

    @Test
    fun deletedStateSurvivesRelaunch() {
        val f = tmp.root.resolve("collection.json")
        store(f).delete(listOf("a"))
        val reopened = CollectionStore(backingFile = f, clock = { now })
        assertEquals(listOf("b", "c"), reopened.items().map { it.id })
        assertEquals(listOf("a"), reopened.deleted().map { it.id })
    }

    @Test
    fun collectionFilesWrittenBeforeThisFieldExistedStillLoad() {
        val f = tmp.root.resolve("collection.json")
        f.writeText(
            """[{"id":"old","comicId":"asm-129","gradeStr":"9.4","provenanceDisplay":"Graded","totalDeduction":0.9,"owned":true,"acceptedAtEpochMs":5}]""",
        )
        val s = CollectionStore(backingFile = f)
        val item = assertNotNull(s.items().singleOrNull())
        assertNull(item.deletedAtEpochMs)
        assertFalse(s.deleted().isNotEmpty())
    }
}

class RecentlyDeletedRulesTest {
    private val utc = ZoneId.of("UTC")
    private fun ms(iso: String) = java.time.Instant.parse(iso).toEpochMilli()

    @Test
    fun expiryIsExactlyThirtyDaysAfterTheDelete() {
        assertEquals(30, RecentlyDeletedRules.RETENTION_DAYS)
        assertEquals(1_000L + 30L * 24 * 3600 * 1000, RecentlyDeletedRules.expiresAt(1_000L))
    }

    @Test
    fun daysLeftCountsCalendarDaysToExpiry() {
        val deleted = ms("2026-09-09T14:00:00Z")
        listOf(
            "2026-09-10T09:00:00Z" to 29, "2026-10-08T09:00:00Z" to 1, "2026-10-09T01:00:00Z" to 0,
            "2026-10-09T23:00:00Z" to 0, "2026-10-12T09:00:00Z" to 0,
        ).forEach { (now, expected) ->
            assertEquals(expected, RecentlyDeletedRules.daysLeft(deleted, ms(now), utc), now)
        }
    }

    @Test
    fun daysLeftUsesTheGivenTimeZone() {
        val deleted = ms("2026-09-10T02:00:00Z") // Sep 9, 22:00 New York
        val now = ms("2026-10-09T16:00:00Z")
        assertEquals(0, RecentlyDeletedRules.daysLeft(deleted, now, ZoneId.of("America/New_York")))
        assertEquals(1, RecentlyDeletedRules.daysLeft(deleted, now, utc))
    }

    @Test
    fun labelsAreWordsAndWarnAtThreeDaysOrFewer() {
        listOf(
            24 to "24 days left", 4 to "4 days left", 3 to "Expires in 3 days", 2 to "Expires in 2 days",
            1 to "Expires tomorrow", 0 to "Expires today",
        ).forEach { (days, label) ->
            assertEquals(label, RecentlyDeletedRules.expiryLabel(days))
            assertEquals(days <= 3, RecentlyDeletedRules.isExpiringSoon(days))
        }
    }
}
