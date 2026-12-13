package com.comicgrader.app.collection.sync

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue
import org.junit.After
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith

/**
 * The phone's cache of the server collection (mobile/wire_contract_v1.md, "Collection change feed").
 * Written before the implementation: it fails until `SyncedCollectionDb`, `SyncedSort` and the
 * wire models exist.
 */
@RunWith(AndroidJUnit4::class)
class SyncedCollectionDbTest {
    private lateinit var context: Context
    private lateinit var db: SyncedCollectionDb

    @Before
    fun open() {
        context = ApplicationProvider.getApplicationContext()
        db = SyncedCollectionDb(context, name = null) // in-memory
    }

    @After
    fun close() = db.close()

    private fun item(
        id: String,
        seq: Long,
        title: String = "Amazing Spider-Man",
        issue: String? = "129",
        grade: Double? = 8.0,
        fmv: Double? = null,
        character: String? = null,
        deletedAt: String? = null,
        createdAt: String = "2026-01-01T00:00:00+00:00",
        job: String? = null,
    ) = ServerCollectionItem(
        id = id, title = title, issueNumber = issue, grade = grade, fmvValue = fmv,
        primaryCharacter = character, deletedAt = deletedAt, createdAt = createdAt, jobId = job, changeSeq = seq,
    )

    private fun page(items: List<ServerCollectionItem> = emptyList(), purged: List<String> = emptyList(),
                     cursor: Long = items.maxOfOrNull { it.changeSeq } ?: 0, more: Boolean = false) =
        CollectionChangesResponse(items = items, purged = purged, cursor = cursor, hasMore = more)

    @Test
    fun aReopenedReviewShowsOnlyAPreviousGradeUntilRelocked() {
        db.applyPage(page(listOf(item("a", 1, grade = 6.5, fmv = 80.0))))
        db.applyPage(page(listOf(item("a", 2, grade = null).copy(previousGrade = 6.5))))
        val item = db.items(SyncedSort.NEWEST).single()
        assertNull(item.grade)
        assertNull(item.fmvValue)
        assertEquals("In review", item.toCollectionItem().gradeStr)
        assertEquals("Previous grade 6.5", item.toCollectionItem().provenanceDisplay)
        db.applyPage(page(listOf(item("a", 3, grade = 7.0))))
        assertNull(db.items(SyncedSort.NEWEST).single().previousGrade)
    }

    @Test
    fun startsEmptyAtCursorZero() {
        assertEquals(0L, db.cursor())
        assertEquals(0, db.count())
        assertTrue(db.items(SyncedSort.NEWEST).isEmpty())
    }

    @Test
    fun appliesRowsAndStoresTheCursorTogether() {
        db.applyPage(page(listOf(item("a", 5), item("b", 6))))
        assertEquals(2, db.count())
        assertEquals(6L, db.cursor())
    }

    @Test
    fun aNewerVersionReplacesTheRow() {
        db.applyPage(page(listOf(item("a", 5, grade = 8.0))))
        db.applyPage(page(listOf(item("a", 9, grade = 9.4))))
        assertEquals(1, db.count())
        assertEquals(9.4, db.items(SyncedSort.NEWEST).single().grade)
    }

    @Test
    fun anOlderOrRepeatedVersionIsIgnored() {
        db.applyPage(page(listOf(item("a", 9, grade = 9.4))))
        db.applyPage(page(listOf(item("a", 5, grade = 8.0)), cursor = 5))
        db.applyPage(page(listOf(item("a", 9, grade = 1.0))))
        assertEquals(9.4, db.items(SyncedSort.NEWEST).single().grade)
    }

    @Test
    fun theCursorNeverMovesBackwards() {
        db.applyPage(page(listOf(item("a", 9))))
        db.applyPage(page(cursor = 3))
        assertEquals(9L, db.cursor())
    }

    @Test
    fun aTombstoneLeavesTheListAndEntersRecentlyDeleted() {
        db.applyPage(page(listOf(item("a", 5), item("b", 6))))
        db.applyPage(page(listOf(item("a", 7, deletedAt = "2026-10-09T12:00:00+00:00"))))
        assertEquals(listOf("b"), db.items(SyncedSort.NEWEST).map { it.id })
        assertEquals(listOf("a"), db.deleted().map { it.id })
        assertEquals(1, db.count())
    }

    @Test
    fun aRestoredRowComesBack() {
        db.applyPage(page(listOf(item("a", 5, deletedAt = "2026-10-09T12:00:00+00:00"))))
        db.applyPage(page(listOf(item("a", 8, deletedAt = null))))
        assertEquals(listOf("a"), db.items(SyncedSort.NEWEST).map { it.id })
        assertTrue(db.deleted().isEmpty())
    }

    @Test
    fun purgedIdsAreRemovedFromBothLists() {
        db.applyPage(page(listOf(item("a", 5), item("b", 6, deletedAt = "2026-10-09T12:00:00+00:00"))))
        db.applyPage(page(purged = listOf("a", "b", "never-seen"), cursor = 10))
        assertEquals(0, db.count())
        assertTrue(db.deleted().isEmpty())
        assertEquals(10L, db.cursor())
    }

    @Test
    fun aFailedPageChangesNothing() {
        db.applyPage(page(listOf(item("a", 5))))
        val bad = page(listOf(item("b", 6), item("c", 7)), cursor = 7)
        // an item the cache cannot store (blank id) must roll the whole page back, cursor included
        val broken = bad.copy(items = bad.items + item("", 8))
        runCatching { db.applyPage(broken) }
        assertEquals(1, db.count())
        assertEquals(5L, db.cursor())
    }

    @Test
    fun resetEmptiesTheCacheAndTheCursor() {
        db.applyPage(page(listOf(item("a", 5))))
        db.reset()
        assertEquals(0, db.count())
        assertEquals(0L, db.cursor())
    }

    // ----------------------------------------------------------------- sorting

    private fun seed() = db.applyPage(
        page(
            listOf(
                item("cheap", 1, title = "Hulk", issue = "2", grade = 6.0, fmv = 20.0, character = "Hulk", createdAt = "2026-03-01T00:00:00+00:00"),
                item("dear", 2, title = "Hulk", issue = "10", grade = 9.8, fmv = 900.0, character = "Hulk", createdAt = "2026-01-01T00:00:00+00:00"),
                item("nogrdnoval", 3, title = "Batman", issue = "1", grade = null, fmv = null, character = null, createdAt = "2026-02-01T00:00:00+00:00"),
                item("bat", 4, title = "Batman", issue = "423", grade = 7.0, fmv = 55.5, character = "Batman", createdAt = "2026-04-01T00:00:00+00:00"),
            ),
        ),
    )

    private fun order(sort: SyncedSort) = db.items(sort).map { it.id }

    @Test
    fun valueHighPutsTheDearestFirstAndUnknownLast() {
        seed()
        assertEquals(listOf("dear", "bat", "cheap", "nogrdnoval"), order(SyncedSort.VALUE_HIGH))
    }

    @Test
    fun valueLowPutsTheCheapestFirstAndUnknownStillLast() {
        seed()
        assertEquals(listOf("cheap", "bat", "dear", "nogrdnoval"), order(SyncedSort.VALUE_LOW))
    }

    @Test
    fun gradeSortsBothWaysWithUngradedLast() {
        seed()
        assertEquals(listOf("dear", "bat", "cheap", "nogrdnoval"), order(SyncedSort.GRADE_HIGH))
        assertEquals(listOf("cheap", "bat", "dear", "nogrdnoval"), order(SyncedSort.GRADE_LOW))
    }

    @Test
    fun characterSortsAlphabeticallyWithUnknownLast() {
        seed()
        assertEquals(listOf("bat", "cheap", "dear", "nogrdnoval"), order(SyncedSort.CHARACTER_AZ))
    }

    @Test
    fun nameSortIsNaturalSoIssueTwoPrecedesIssueTen() {
        seed()
        assertEquals(listOf("nogrdnoval", "bat", "cheap", "dear"), order(SyncedSort.NAME_AZ))
        assertEquals(listOf("dear", "cheap", "bat", "nogrdnoval"), order(SyncedSort.NAME_ZA))
    }

    @Test
    fun newestAndOldestUseTheCreatedDate() {
        seed()
        assertEquals(listOf("bat", "cheap", "nogrdnoval", "dear"), order(SyncedSort.NEWEST))
        assertEquals(listOf("dear", "nogrdnoval", "cheap", "bat"), order(SyncedSort.OLDEST))
    }

    @Test
    fun equalKeysKeepAStableOrderById() {
        db.applyPage(page(listOf(item("b", 1, fmv = 10.0), item("a", 2, fmv = 10.0), item("c", 3, fmv = 10.0))))
        assertEquals(listOf("a", "b", "c"), order(SyncedSort.VALUE_HIGH))
        assertEquals(listOf("a", "b", "c"), order(SyncedSort.VALUE_HIGH))
    }

    @Test
    fun sortParsingFallsBackToTheDefault() {
        assertEquals(SyncedSort.DEFAULT, SyncedSort.parse(null))
        assertEquals(SyncedSort.DEFAULT, SyncedSort.parse("NOPE"))
        assertEquals(SyncedSort.VALUE_HIGH, SyncedSort.parse("VALUE_HIGH"))
    }

    @Test
    fun theValueDateTravelsWithTheValue() {
        db.applyPage(page(listOf(item("a", 1, fmv = 12.5).copy(fmvLastUpdated = "2026-10-01T00:00:00+00:00"))))
        val row = db.items(SyncedSort.NEWEST).single()
        assertEquals(12.5, row.fmvValue)
        assertEquals("2026-10-01T00:00:00+00:00", row.fmvLastUpdated)
        assertNull(db.items(SyncedSort.NEWEST).single().primaryCharacter)
    }

    @Test
    fun lookupByIdFindsLiveAndDeletedRows() {
        db.applyPage(page(listOf(item("a", 1), item("d", 2, deletedAt = "2026-10-09T12:00:00+00:00"))))
        assertEquals("a", db.get("a")?.id)
        assertEquals("d", db.get("d")?.id)
        assertNull(db.get("zzz"))
        assertFalse(db.get("a")!!.isDeleted)
        assertTrue(db.get("d")!!.isDeleted)
    }

    @Test
    fun twentyThousandRowsLoadAndSortQuickly() {
        val rows = (1..20_000).map { item("id$it", it.toLong(), title = "Book $it", fmv = (it % 997).toDouble()) }
        rows.chunked(500).forEach { db.applyPage(page(it)) }
        val t0 = System.nanoTime()
        val sorted = db.items(SyncedSort.VALUE_HIGH)
        val ms = (System.nanoTime() - t0) / 1_000_000
        assertEquals(20_000, sorted.size)
        assertTrue(ms < 3_000, "sorting 20k rows took $ms ms")
    }

    // ------------------------------------------------------------ whose cache this is

    @Test
    fun aNewCacheAdoptsItsFirstOwnerWithoutLosingAnything() {
        db.applyPage(page(listOf(item("a", 1))))
        assertFalse(db.ensureOwner("user-1"))
        assertEquals(1, db.count())
        assertEquals("user-1", db.owner())
    }

    @Test
    fun theSameOwnerKeepsTheCache() {
        db.ensureOwner("user-1")
        db.applyPage(page(listOf(item("a", 1))))
        assertFalse(db.ensureOwner("user-1"))
        assertEquals(1, db.count())
        assertEquals(1L, db.cursor())
    }

    @Test
    fun aDifferentOwnerWipesEverythingAndTheCursor() {
        db.ensureOwner("user-1")
        db.applyPage(page(listOf(item("a", 1), item("d", 2, deletedAt = "2026-10-09T12:00:00+00:00"))))
        assertTrue(db.ensureOwner("user-2"))
        assertEquals(0, db.count())
        assertTrue(db.deleted().isEmpty())
        assertEquals(0L, db.cursor())
        assertEquals("user-2", db.owner())
    }

    @Test
    fun signedOutWipesTheCacheAndLeavesNoOwner() {
        db.ensureOwner("user-1")
        db.applyPage(page(listOf(item("a", 1))))
        assertTrue(db.ensureOwner(null))
        assertEquals(0, db.count())
        assertNull(db.owner())
    }
}
