package com.comicgrader.app.collection

import kotlinx.serialization.json.Json
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** Ticket 09: accepting an Audit result saves a local owned record. */
class CollectionStoreTest {

    @get:Rule
    val tmp = TemporaryFolder()

    @Test
    fun acceptRecordsOwnedTrue() {
        val store = CollectionStore()
        val item = store.accept(
            comicId = "comic-9",
            gradeStr = "9.4",
            provenanceDisplay = "Graded, user-adjusted",
            totalDeduction = 0.9,
            id = "coll-1",
        )
        assertTrue(item.owned)
        assertEquals(1, store.count())
        assertEquals("Graded, user-adjusted", store.items().single().provenanceDisplay)
    }

    @Test
    fun fileBackedStoreSurvivesRelaunch() {
        val ticks = longArrayOf(1000)
        val first = CollectionStore(backingFile = tmp.root.resolve("collection.json"), clock = { 1000 })
        first.accept("comic-9", "7.0", "Graded", 3.4, id = "coll-1")
        val reopened = CollectionStore(backingFile = tmp.root.resolve("collection.json"), clock = { 1000 })
        val reloaded = reopened.items().single()
        assertEquals("coll-1", reloaded.id)
        assertTrue(reloaded.owned)
    }

    @Test
    fun multipleAcceptsAccumulate() {
        val store = CollectionStore(clock = { 1 })
        store.accept("a", "9.4", "Graded", 0.9, id = "x1")
        store.accept("b", "6.5", "Self-graded", 2.0, id = "x2")
        assertEquals(2, store.count())
    }

    @Test
    fun persistedFileIsReadableJson() {
        val f = tmp.root.resolve("collection.json")
        CollectionStore(backingFile = f).accept("comic-1", "9.8", "Certified", 0.0, id = "c1")
        val parsed = Json.parseToJsonElement(f.readText()).toString()
        assertTrue(parsed.contains("\"owned\":true"))
    }

    @Test
    fun acceptancePersistsAcrossStoreRecreationFromSameFile() {
        // WO-D finding 7: an Accept on one store instance must be visible to
        // a completely new store instance created from the same file.
        val file = tmp.root.resolve("collection.json")
        val first = CollectionStore(backingFile = file, clock = { 1000 })
        first.accept("comic-9", "7.0", "Graded", 4.4, id = "coll-1")

        val recreated = CollectionStore(backingFile = file, clock = { 2000 })
        val reloaded = recreated.items().single()
        assertEquals("coll-1", reloaded.id)
        assertEquals("comic-9", reloaded.comicId)
        assertEquals("Graded", reloaded.provenanceDisplay)
        assertEquals(4.4, reloaded.totalDeduction)

        // A second accept on the recreated store accumulates and persists.
        recreated.accept("comic-10", "9.4", "Self-graded", 0.9, id = "coll-2")
        val again = CollectionStore(backingFile = file, clock = { 3000 })
        assertEquals(listOf("coll-1", "coll-2"), again.items().map { it.id })
    }
}
