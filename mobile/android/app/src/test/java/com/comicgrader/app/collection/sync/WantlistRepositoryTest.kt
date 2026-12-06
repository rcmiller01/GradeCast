package com.comicgrader.app.collection.sync

import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.displayName
import com.comicgrader.app.network.comicGraderJson
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertTrue
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory

/**
 * The wantlist on Android (alpha plan M4.5, gap G5; Robert, 14 Oct: add, save and sync). A wanted comic is a row of
 * the account's own collection in the state "wishlist" (plan decision 2.5), so the phone reads it from the synced
 * cache, adds it through POST api/collection/wantlist (never the /wantlist deal-alert router), and removes it into
 * Recently deleted through the ops queue like any comic. Written before the implementation.
 */
@RunWith(AndroidJUnit4::class)
class WantlistRepositoryTest {
    private lateinit var server: MockWebServer
    private lateinit var db: SyncedCollectionDb
    private lateinit var writer: CollectionWriter
    private lateinit var wantlist: WantlistRepository

    @Before
    fun start() {
        server = MockWebServer().also { it.start() }
        db = SyncedCollectionDb(ApplicationProvider.getApplicationContext(), name = null)
        var n = 0
        writer = CollectionWriter(db, retrofit().create(CollectionOpsApi::class.java), clock = { 1_790_000_000_000L }, newOpId = { "op-${++n}" })
        wantlist = WantlistRepository(db, writer, retrofit().create(WantlistApi::class.java))
    }

    @After
    fun stop() {
        db.close()
        runCatching { server.shutdown() }
    }

    private fun retrofit(): Retrofit = Retrofit.Builder()
        .baseUrl(server.url("/"))
        .client(OkHttpClient())
        .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType()))
        .build()

    private fun row(id: String, title: String, state: String, seq: Long, created: String, deleted: String? = null) = ServerCollectionItem(
        id = id, title = title, issueNumber = "1", publisher = "Marvel", year = 1963, state = state, changeSeq = seq,
        createdAt = created, deletedAt = deleted,
    )

    private fun seed(vararg rows: ServerCollectionItem) =
        db.applyPage(CollectionChangesResponse(items = rows.toList(), cursor = rows.maxOf { it.changeSeq }))

    private fun added(id: String, title: String, issue: String, created: Boolean = true) = server.enqueue(
        MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(
            """{"item":{"id":"$id","user_id":"u1","title":"$title","issue_number":"$issue","publisher":"DC","year":1939,
               "variant":null,"gcd_issue_id":null,"state":"wishlist","grading_state":"fuzzy","grade":null,
               "notes":"Any grade","tags":[],"created_at":"2026-11-12T15:00:00+00:00","updated_at":"2026-11-12T15:00:00+00:00",
               "possible_duplicate":false},"created":$created}""",
        ),
    )

    @Test
    fun wantedComicsAreTheLiveWishlistRowsNewestFirstAndNotInTheCollectionsBooks() {
        seed(
            row("own", "Fantastic Four", "owned", 1, "2026-11-01T00:00:00+00:00"),
            row("w-old", "Avengers", "wishlist", 2, "2026-11-02T00:00:00+00:00"),
            row("w-new", "X-Men", "wishlist", 3, "2026-11-03T00:00:00+00:00"),
            row("w-gone", "Daredevil", "wishlist", 4, "2026-11-04T00:00:00+00:00", deleted = "2026-11-05T00:00:00+00:00"),
        )
        assertEquals(listOf("w-new", "w-old"), wantlist.wanted().map { it.id })
        assertTrue(wantlist.wanted().all { it.wanted })
        // Wanted comics belong on the wantlist, not among the books you have (the web does the same, M2.5).
        assertEquals(listOf("own"), db.items(SyncedSort.NEWEST).map { it.id })
        // A removed wanted comic waits in Recently deleted like any comic (plan decision 2.5).
        assertEquals(listOf("w-gone"), db.deleted().map { it.id })
    }

    // Robert, 13 Nov: the phone's wantlist add searches the catalogue (GCD), as the web's does.

    @Test
    fun theCatalogueIsSearchedLikeTheWebTitleThenIssue() = runBlocking {
        server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setBody(
            """{"results":[{"gcd_id":"123","title":"The Amazing Spider-Man","issue_number":"300","publisher":"Marvel",
               "year":1963,"publication_date":"May 1988","variant":null,"source":"gcd"}]}"""))
        val found = assertIs<CatalogSearch.Found>(wantlist.search(" Amazing Spider-Man #300 "))
        assertEquals("The Amazing Spider-Man", found.issues.single().title)
        assertEquals("/account-settings/gcd-search?query=Amazing%20Spider-Man&issue_number=300", server.takeRequest().path)
    }

    @Test
    fun aCatalogueThatCannotBeReachedSaysTheComicCanStillBeAddedByHand() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(503).setBody("""{"detail":"GCD catalog is unavailable. Please try again later."}"""))
        val failed = assertIs<CatalogSearch.Failed>(wantlist.search("Hulk"))
        assertEquals("GCD catalog is unavailable. Please try again later. You can still add a comic by hand.", failed.message)
    }

    @Test
    fun aFoundIssueIsWantedWithItsCatalogueIdVariantAndTheYearItCameOut() = runBlocking {
        val issue = CatalogIssue(gcdId = "123", title = "The Amazing Spider-Man", issueNumber = "300", publisher = "Marvel",
            year = 1963, publicationDate = "May 1988", variant = "Newsstand")
        val input = WantlistRepository.inputFor(issue)
        assertEquals(1988, input.year)                     // not 1963, the year the series began
        added("w9", "The Amazing Spider-Man", "300")
        wantlist.add(input)
        val body = comicGraderJson.parseToJsonElement(server.takeRequest().body.readUtf8()).jsonObject
        assertEquals(123, body["gcd_issue_id"]!!.jsonPrimitive.int)
        assertEquals("Newsstand", body["variant"]!!.jsonPrimitive.content)
        assertEquals(1988, body["year"]!!.jsonPrimitive.int)
    }

    @Test
    fun addingPostsToTheCollectionsWantlistRouteAndShowsTheComicAtOnce() = runBlocking {
        added("w1", "Detective Comics", "27")
        val result = wantlist.add(WantedComicInput(title = " Detective Comics ", issueNumber = "27", publisher = "DC", year = 1939, notes = "Any grade"))
        val sent = server.takeRequest()
        assertEquals("POST", sent.method)
        assertEquals("/api/collection/wantlist", sent.path)
        val body = comicGraderJson.parseToJsonElement(sent.body.readUtf8()).jsonObject
        assertEquals("Detective Comics", body["title"]!!.jsonPrimitive.content)
        assertEquals("27", body["issue_number"]!!.jsonPrimitive.content)
        assertEquals("DC", body["publisher"]!!.jsonPrimitive.content)
        assertEquals(1939, body["year"]!!.jsonPrimitive.int)
        assertEquals("Any grade", body["notes"]!!.jsonPrimitive.content)
        val ok = assertIs<WantlistAddResult.Added>(result)
        assertFalse(ok.alreadyThere)
        assertEquals("Added Detective Comics #27 to your wantlist", ok.message)
        val shown = wantlist.wanted().single()
        assertEquals("w1", shown.id)
        assertEquals("Detective Comics #27", shown.displayName)
        assertEquals("Any grade", shown.notes)
        // Adding is not a queued change: nothing waits to be sent.
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun theFeedsVersionOfAnAddedComicReplacesTheOneShownAtOnce() = runBlocking {
        added("w1", "Detective Comics", "27")
        wantlist.add(WantedComicInput(title = "Detective Comics", issueNumber = "27"))
        db.applyPage(CollectionChangesResponse(items = listOf(row("w1", "Detective Comics (1937)", "wishlist", 9, "2026-11-12T15:00:00+00:00")), cursor = 9))
        assertEquals(listOf("Detective Comics (1937) #1"), wantlist.wanted().map { it.displayName })
    }

    @Test
    fun theSameComicAddedAgainIsOneEntryAndSaysSo() = runBlocking {
        added("w1", "Detective Comics", "27", created = false)
        val result = assertIs<WantlistAddResult.Added>(wantlist.add(WantedComicInput(title = "Detective Comics", issueNumber = "27")))
        assertTrue(result.alreadyThere)
        assertEquals("Detective Comics #27 is already on your wantlist", result.message)
        assertEquals(1, wantlist.wanted().size)
    }

    @Test
    fun addingAgainAComicJustRemovedOnThisPhoneBringsItBack() = runBlocking {
        seed(row("w1", "Detective Comics", "wishlist", 1, "2026-11-01T00:00:00+00:00"))
        wantlist.remove("w1")
        assertTrue(wantlist.wanted().isEmpty())
        // The removal has not reached the node yet, so the node still has it and answers "already there".
        added("w1", "Detective Comics", "1", created = false)
        assertIs<WantlistAddResult.Added>(wantlist.add(WantedComicInput(title = "Detective Comics", issueNumber = "1")))
        assertEquals(listOf("w1"), wantlist.wanted().map { it.id })
        assertEquals(listOf("delete", "restore"), writer.pending().map { it.type })
    }

    @Test
    fun withoutAConnectionNothingIsAddedOrQueuedAndTheReasonIsGiven() = runBlocking {
        server.shutdown()
        val result = assertIs<WantlistAddResult.NotAdded>(wantlist.add(WantedComicInput(title = "Detective Comics", issueNumber = "27")))
        assertEquals("Not added. Check your connection and try again.", result.message)
        assertTrue(wantlist.wanted().isEmpty())
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun aRefusedComicSaysWhatToCheck() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(422).setBody("""{"detail":[{"msg":"bad"}]}"""))
        val result = assertIs<WantlistAddResult.NotAdded>(wantlist.add(WantedComicInput(title = "Detective Comics", year = 1939)))
        assertEquals("Not added. Check the title, issue and year.", result.message)
    }

    @Test
    fun aMissingTitleOrAYearOutOfRangeIsRefusedWithoutAsking() = runBlocking {
        assertIs<WantlistAddResult.NotAdded>(wantlist.add(WantedComicInput(title = "   ")))
        assertIs<WantlistAddResult.NotAdded>(wantlist.add(WantedComicInput(title = "Detective Comics", year = 39)))
        assertEquals(0, server.requestCount)
    }

    @Test
    fun removingGoesToRecentlyDeletedThroughTheQueueAndUndoBringsItBack() {
        seed(row("w1", "Detective Comics", "wishlist", 1, "2026-11-01T00:00:00+00:00"))
        wantlist.remove("w1")
        assertTrue(wantlist.wanted().isEmpty())
        assertEquals(listOf("w1"), db.deleted().map { it.id })
        assertEquals(listOf("delete"), writer.pending().map { it.type })
        wantlist.undoRemove("w1")
        assertEquals(listOf("w1"), wantlist.wanted().map { it.id })
        assertEquals(listOf("delete", "restore"), writer.pending().map { it.type })
    }

    @Test
    fun iHaveItNowMovesTheComicIntoTheCollection() {
        seed(row("w1", "Detective Comics", "wishlist", 1, "2026-11-01T00:00:00+00:00"))
        assertTrue(wantlist.haveIt("w1"))
        assertTrue(wantlist.wanted().isEmpty())
        assertEquals(listOf("w1"), db.items(SyncedSort.NEWEST).map { it.id })
        val op = writer.pending().single()
        assertEquals("edit", op.type)
        assertEquals("owned", op.fields!!["state"]!!.jsonPrimitive.content)
    }
}
