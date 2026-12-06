package com.comicgrader.app.collection.sync

import kotlin.test.assertEquals
import org.junit.Test

/** The screen model carries the user's own details through the cache mapping. Written before the implementation. */
class EditToWriterMappingTest {
    @Test
    fun notesLocationPriceAndTagsReachTheScreenRow() {
        val item = SyncedItem(id = "a", title = "Hulk", notes = "n", location = "Box", purchasePrice = 12.5, tags = listOf("key"), changeSeq = 1).toCollectionItem()
        assertEquals("n", item.notes)
        assertEquals("Box", item.location)
        assertEquals(12.5, item.purchasePrice)
        assertEquals(listOf("key"), item.tags)
    }

    @Test
    fun theServerRowsLocationComesFromStateDetails() {
        val row = ServerCollectionItem(
            id = "a", title = "Hulk", changeSeq = 1,
            stateDetails = kotlinx.serialization.json.JsonObject(mapOf("location" to kotlinx.serialization.json.JsonPrimitive("Shelf 2"))),
        )
        assertEquals("Shelf 2", row.location)
    }
}
