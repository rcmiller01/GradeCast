package com.comicgrader.app.collection.sync

import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.CollectionSort
import com.comicgrader.app.collection.displayName
import com.comicgrader.app.collection.sortedFor
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue
import org.junit.Test

/**
 * How a cached server row becomes a screen row, and the two sorts the cache adds (Value, Character).
 * Written before the implementation.
 */
class SyncedItemMappingTest {
    private fun synced(
        id: String = "s1", title: String = "Hulk", issue: String? = "181", grade: Double? = 9.4, source: String? = "ai_premium",
        fmv: Double? = 120.0, fmvAt: String? = "2026-10-01T00:00:00+00:00", character: String? = "Hulk",
        job: String? = "job-181", capture: String? = null, created: String? = "2026-10-09T12:00:00+00:00",
        deleted: String? = null,
    ) = SyncedItem(
        id = id, title = title, issueNumber = issue, publisher = "Marvel", year = 1974, grade = grade, gradeSource = source,
        fmvValue = fmv, fmvLastUpdated = fmvAt, primaryCharacter = character, jobId = job, captureSubmissionId = capture,
        createdAt = created, deletedAt = deleted, changeSeq = 1,
    )

    @Test
    fun theServerIdBecomesTheScreenId() {
        assertEquals("s1", synced().toCollectionItem().id)
    }

    @Test
    fun theGradeIsThePrintedNumberAndUngradedIsNotANumber() {
        assertEquals("9.4", synced(grade = 9.4).toCollectionItem().gradeStr)
        assertNull(synced(grade = null).toCollectionItem().gradeStr.toDoubleOrNull())
    }

    @Test
    fun provenanceWordingMatchesTheSharedStates() {
        assertEquals("Graded", synced(source = "ai_premium").toCollectionItem().provenanceDisplay)
        assertEquals("Graded", synced(source = "ai_fuzzy").toCollectionItem().provenanceDisplay)
        assertEquals("Graded, user-adjusted", synced(source = "manual").toCollectionItem().provenanceDisplay)
        assertEquals("Certified", synced(source = "certified").toCollectionItem().provenanceDisplay)
        assertEquals("Not graded yet", synced(grade = null, source = null).toCollectionItem().provenanceDisplay)
    }

    @Test
    fun identityValueAndCharacterCarryOver() {
        val item = synced().toCollectionItem()
        assertEquals("Hulk #181", item.displayName)
        assertEquals("Marvel", item.publisher)
        assertEquals(1974, item.year)
        assertEquals(120.0, item.fmvValue)
        assertEquals("2026-10-01T00:00:00+00:00", item.fmvUpdated)
        assertEquals("Hulk", item.primaryCharacter)
        assertTrue(item.fromServer)
    }

    @Test
    fun theComicIdIsTheJobIdThenTheCaptureThenTheServerId() {
        assertEquals("job-181", synced(job = "job-181", capture = "cap-1").toCollectionItem().comicId)
        assertEquals("cap-1", synced(job = null, capture = "cap-1").toCollectionItem().comicId)
        assertEquals("s1", synced(job = null, capture = null).toCollectionItem().comicId)
    }

    @Test
    fun datesBecomeEpochMillisAndDeletedStaysNullWhenLive() {
        val live = synced().toCollectionItem()
        assertEquals(java.time.OffsetDateTime.parse("2026-10-09T12:00:00+00:00").toInstant().toEpochMilli(), live.acceptedAtEpochMs)
        assertNull(live.deletedAtEpochMs)
        val gone = synced(deleted = "2026-10-09T13:00:00+00:00").toCollectionItem()
        assertEquals(java.time.OffsetDateTime.parse("2026-10-09T13:00:00+00:00").toInstant().toEpochMilli(), gone.deletedAtEpochMs)
    }

    @Test
    fun anUnreadableDateNeverCrashes() {
        assertEquals(0L, synced(created = "not a date").toCollectionItem().acceptedAtEpochMs)
        assertEquals(0L, synced(created = null).toCollectionItem().acceptedAtEpochMs)
    }

    // -------------------------------------------------------------------- sorts

    private fun rows() = listOf(
        synced("cheap", fmv = 20.0, character = "Hulk", title = "Hulk", issue = "2"),
        synced("dear", fmv = 900.0, character = "Hulk", title = "Hulk", issue = "10"),
        synced("none", fmv = null, character = null, title = "Batman", issue = "1"),
        synced("bat", fmv = 55.5, character = "Batman", title = "Batman", issue = "423"),
    ).map { it.toCollectionItem() }

    @Test
    fun valueSortsPutUnknownLastBothWays() {
        assertEquals(listOf("dear", "bat", "cheap", "none"), rows().sortedFor(CollectionSort.VALUE_HIGH).map { it.id })
        assertEquals(listOf("cheap", "bat", "dear", "none"), rows().sortedFor(CollectionSort.VALUE_LOW).map { it.id })
    }

    @Test
    fun characterSortIsAlphabeticalWithUnknownLastAndStableTies() {
        assertEquals(listOf("bat", "cheap", "dear", "none"), rows().sortedFor(CollectionSort.CHARACTER_AZ).map { it.id })
    }

    @Test
    fun aBlankCharacterCountsAsUnknown() {
        val blank = synced("blank", character = "  ").toCollectionItem()
        val real = synced("real", character = "Zorro").toCollectionItem()
        assertEquals(listOf("real", "blank"), listOf(blank, real).sortedFor(CollectionSort.CHARACTER_AZ).map { it.id })
    }

    @Test
    fun localCollectionsOfferTheOriginalSixSortsAndSyncedOnesAddValueAndCharacter() {
        assertEquals(6, CollectionSort.LOCAL_OPTIONS.size)
        assertFalse(CollectionSort.VALUE_HIGH in CollectionSort.LOCAL_OPTIONS)
        assertFalse(CollectionSort.CHARACTER_AZ in CollectionSort.LOCAL_OPTIONS)
        assertEquals(9, CollectionSort.SYNCED_OPTIONS.size)
        assertTrue(CollectionSort.VALUE_HIGH in CollectionSort.SYNCED_OPTIONS && CollectionSort.VALUE_LOW in CollectionSort.SYNCED_OPTIONS)
        assertTrue(CollectionSort.CHARACTER_AZ in CollectionSort.SYNCED_OPTIONS)
    }

    @Test
    fun aSavedValueSortIsKeptByParsing() {
        assertEquals(CollectionSort.VALUE_HIGH, CollectionSort.parse("VALUE_HIGH"))
    }

    @Test
    fun oldLocalFilesStillLoadWithoutTheNewFields() {
        val old = """{"id":"a","comicId":"c","gradeStr":"8.0","provenanceDisplay":"Graded","totalDeduction":1.0,"acceptedAtEpochMs":5}"""
        val item = kotlinx.serialization.json.Json.decodeFromString<CollectionItem>(old)
        assertNull(item.fmvValue)
        assertFalse(item.fromServer)
        assertFalse(item.wanted)
    }

    @Test
    fun aWishlistRowIsWantedAndNotOwned() {
        val item = synced(grade = null, source = null).copy(state = "wishlist").toCollectionItem()
        assertTrue(item.wanted)
        assertFalse(item.owned)
        assertFalse(synced().toCollectionItem().wanted)
    }
}
