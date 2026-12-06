package com.comicgrader.app.collection

import com.comicgrader.app.ui.results.AuditResult
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

private fun item(
    id: String, comicId: String = id, grade: String = "9.0", at: Long = 1_000,
    title: String? = null, issue: String? = null,
) = CollectionItem(
    id = id, comicId = comicId, gradeStr = grade, provenanceDisplay = "Graded", totalDeduction = 0.0,
    owned = true, acceptedAtEpochMs = at, title = title, issueNumber = issue,
)

class CollectionSortTest {
    private val hulk = item("a", grade = "9.4", at = 300, title = "Hulk", issue = "181")
    private val asm = item("b", grade = "8.0", at = 100, title = "Amazing Spider-Man", issue = "129")
    private val thor = item("c", grade = "4.5", at = 200, title = "Thor", issue = "337")
    private val all = listOf(hulk, asm, thor)

    private fun order(sort: CollectionSort, items: List<CollectionItem> = all) = items.sortedFor(sort).map { it.id }

    @Test
    fun newestAndOldestFollowTheAcceptedDate() {
        assertEquals(listOf("a", "c", "b"), order(CollectionSort.NEWEST))
        assertEquals(listOf("b", "c", "a"), order(CollectionSort.OLDEST))
    }

    @Test
    fun gradeSortsNumericallyNotAsText() {
        val tenAndNine = listOf(item("x", grade = "10.0"), item("y", grade = "9.8"), item("z", grade = "9.0"))
        assertEquals(listOf("x", "y", "z"), order(CollectionSort.GRADE_HIGH, tenAndNine))
        assertEquals(listOf("z", "y", "x"), order(CollectionSort.GRADE_LOW, tenAndNine))
        assertEquals(listOf("a", "b", "c"), order(CollectionSort.GRADE_HIGH))
    }

    @Test
    fun aGradeThatIsNotANumberGoesLastEitherWay() {
        val mixed = listOf(item("n", grade = "pending"), item("h", grade = "9.0"), item("l", grade = "2.0"))
        assertEquals("n", order(CollectionSort.GRADE_HIGH, mixed).last())
        assertEquals("n", order(CollectionSort.GRADE_LOW, mixed).last())
    }

    @Test
    fun nameSortsByTheDisplayNameIgnoringCase() {
        assertEquals(listOf("b", "a", "c"), order(CollectionSort.NAME_AZ))
        assertEquals(listOf("c", "a", "b"), order(CollectionSort.NAME_ZA))
        val mixedCase = listOf(item("1", title = "batman", issue = "1"), item("2", title = "Avengers", issue = "1"))
        assertEquals(listOf("2", "1"), order(CollectionSort.NAME_AZ, mixedCase))
    }

    @Test
    fun issueNumbersCompareAsNumbers() {
        val hulks = listOf(item("10", title = "Hulk", issue = "10"), item("2", title = "Hulk", issue = "2"), item("100", title = "Hulk", issue = "100"))
        assertEquals(listOf("2", "10", "100"), order(CollectionSort.NAME_AZ, hulks))
        assertEquals(listOf("100", "10", "2"), order(CollectionSort.NAME_ZA, hulks))
    }

    @Test
    fun anItemWithoutAnIdentityIsNamedByItsComicId() {
        assertEquals("job-77", item("a", comicId = "job-77").displayName)
        assertEquals("Hulk", item("a", title = "Hulk").displayName)
        assertEquals("Hulk #181", item("a", title = "Hulk", issue = "181").displayName)
    }

    @Test
    fun ties_keepAStableOrderSoRowsNeverJump() {
        val same = listOf(item("b", grade = "9.0", at = 5), item("a", grade = "9.0", at = 5))
        assertEquals(listOf("a", "b"), order(CollectionSort.GRADE_HIGH, same))
        assertEquals(listOf("a", "b"), order(CollectionSort.NEWEST, same))
    }

    @Test
    fun unknownSavedValuesFallBackToTheDefault() {
        assertEquals(CollectionSort.NEWEST, CollectionSort.parse(null))
        assertEquals(CollectionSort.NEWEST, CollectionSort.parse("by_character"))
        assertEquals(CollectionSort.NAME_AZ, CollectionSort.parse("NAME_AZ"))
    }

    @Test
    fun theLocalOptionsPromiseNoDataTheLocalListDoesNotHave() {
        val labels = CollectionSort.LOCAL_OPTIONS.map { it.label.lowercase() }
        assertEquals(false, labels.any { "value" in it || "character" in it || "price" in it })
    }
}

class CollectionSortStoreTest {
    @get:Rule
    val tmp = TemporaryFolder()

    @Test
    fun rememberedAcrossReadsAndDefaultsToNewest() = runBlocking {
        val store = CollectionSortStore.fromFile(tmp.root.resolve("sort.preferences_pb"))
        assertEquals(CollectionSort.NEWEST, store.sort.first())
        store.set(CollectionSort.GRADE_HIGH)
        assertEquals(CollectionSort.GRADE_HIGH, store.sort.first())
    }
}

class CollectionIdentityTest {
    @get:Rule
    val tmp = TemporaryFolder()

    @Test
    fun acceptKeepsTheServedIdentityAndPersistsIt() {
        val file = tmp.root.resolve("collection.json")
        val store = CollectionStore(backingFile = file, clock = { 5 })
        store.accept("job-1", "9.4", "Graded", 0.9, id = "c1",
            identity = ComicIdentity("Amazing Spider-Man", "129", "Marvel", 1974))
        val reopened = CollectionStore(backingFile = file).items().single()
        assertEquals("Amazing Spider-Man #129", reopened.displayName)
        assertEquals("Marvel", reopened.publisher)
        assertEquals(1974, reopened.year)
    }

    @Test
    fun blankIdentityPartsAreDroppedAndNoIdentityStillWorks() {
        val store = CollectionStore(clock = { 5 })
        val blank = store.accept("job-2", "8.0", "Graded", 1.0, id = "c2", identity = ComicIdentity(title = " ", issueNumber = ""))
        assertNull(blank.title)
        assertEquals("job-2", blank.displayName)
        assertEquals("job-3", store.accept("job-3", "7.0", "Graded", 1.0, id = "c3").displayName)
    }

    @Test
    fun recordsSavedBeforeIdentityExistedStillLoad() {
        val file = tmp.root.resolve("collection.json")
        file.writeText("""[{"id":"old","comicId":"job-9","gradeStr":"9.4","provenanceDisplay":"Graded","totalDeduction":0.9,"owned":true,"acceptedAtEpochMs":5}]""")
        val item = assertNotNull(CollectionStore(backingFile = file).items().singleOrNull())
        assertNull(item.title)
        assertEquals("job-9", item.displayName)
    }

    @Test
    fun theServedResultIdentityIsParsedWhenPresent() {
        fun parse(text: String) = AuditResult.fromJson(Json.parseToJsonElement(text) as JsonObject)
        val withIdentity = parse(
            """{"grade_report":{"current_grade":"9.4"},"identity":{"series_name":"Hulk","issue_number":"181","publisher":"Marvel","year":1974}}""",
        )
        assertEquals(ComicIdentity("Hulk", "181", "Marvel", 1974), withIdentity?.identity)
        assertEquals("Hulk", parse("""{"grade_report":{"current_grade":"9.4"},"identity":{"title":"Hulk"}}""")?.identity?.title)
        assertNull(parse("""{"grade_report":{"current_grade":"9.4"}}""")?.identity)
        assertNull(parse("""{"grade_report":{"current_grade":"9.4"},"identity":{"publisher":"Marvel"}}""")?.identity, "a publisher alone does not name a comic")
    }
}
