package com.comicgrader.app.collection.sync

import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.network.comicGraderJson
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertTrue
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory

/**
 * Pulls the server collection into the cache (P2). Written before the implementation.
 * Contract: GET api/collection/changes?cursor=N&limit=500 -> {items, purged, cursor, has_more}.
 */
@RunWith(AndroidJUnit4::class)
class CollectionSyncerTest {
    private lateinit var server: MockWebServer
    private lateinit var db: SyncedCollectionDb
    private lateinit var syncer: CollectionSyncer

    @Before
    fun start() {
        server = MockWebServer().also { it.start() }
        db = SyncedCollectionDb(ApplicationProvider.getApplicationContext(), name = null)
        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .client(OkHttpClient())
            .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType()))
            .build()
            .create(CollectionChangesApi::class.java)
        syncer = CollectionSyncer(api, db)
    }

    @After
    fun stop() {
        db.close()
        server.shutdown()
    }

    private fun json(items: String = "", purged: String = "", cursor: Long, more: Boolean = false) =
        """{"items":[$items],"purged":[$purged],"cursor":$cursor,"has_more":$more}"""

    private fun row(id: String, seq: Long, extra: String = "") =
        """{"id":"$id","title":"Book $id","issue_number":"1","state":"owned","grade":8.0,"change_seq":$seq,"created_at":"2026-01-01T00:00:00+00:00"$extra}"""

    private fun enqueue(body: String, code: Int = 200) =
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body))

    @Test
    fun aFirstSyncAsksForCursorZeroAndFillsTheCache() = runBlocking {
        enqueue(json(row("a", 5) + "," + row("b", 6), cursor = 6))
        val result = syncer.sync()
        assertIs<SyncResult.Synced>(result)
        val request = server.takeRequest()
        assertEquals("/api/collection/changes?cursor=0&limit=500", request.path)
        assertEquals(2, db.count())
        assertEquals(6L, db.cursor())
        assertEquals(1, result.pages)
        assertEquals(2, result.rows)
    }

    @Test
    fun itFollowsHasMoreUntilTheFeedIsCaughtUp() = runBlocking {
        enqueue(json(row("a", 1) + "," + row("b", 2), cursor = 2, more = true))
        enqueue(json(row("c", 3), cursor = 3, more = true))
        enqueue(json(row("d", 4), cursor = 4))
        val result = syncer.sync() as SyncResult.Synced
        assertEquals(3, result.pages)
        assertEquals(4, db.count())
        assertEquals(listOf("/api/collection/changes?cursor=0&limit=500",
            "/api/collection/changes?cursor=2&limit=500", "/api/collection/changes?cursor=3&limit=500"),
            List(3) { server.takeRequest().path })
    }

    @Test
    fun aLaterSyncResumesFromTheStoredCursor() = runBlocking {
        enqueue(json(row("a", 5), cursor = 5))
        syncer.sync()
        server.takeRequest()
        enqueue(json(cursor = 5))
        val result = syncer.sync() as SyncResult.Synced
        assertEquals("/api/collection/changes?cursor=5&limit=500", server.takeRequest().path)
        assertEquals(0, result.rows)
        assertEquals(1, db.count())
    }

    @Test
    fun tombstonesAndPurgedIdsAreApplied() = runBlocking {
        enqueue(json(row("a", 1) + "," + row("b", 2) + "," + row("c", 3), cursor = 3))
        syncer.sync()
        enqueue(json(row("a", 4, ""","deleted_at":"2026-10-09T12:00:00+00:00""""), purged = "\"b\"", cursor = 5))
        syncer.sync()
        assertEquals(listOf("c"), db.items(SyncedSort.NEWEST).map { it.id })
        assertEquals(listOf("a"), db.deleted().map { it.id })
        assertEquals(5L, db.cursor())
    }

    @Test
    fun aFailureMidWayKeepsTheEarlierPagesAndTheCursor() = runBlocking {
        enqueue(json(row("a", 1), cursor = 1, more = true))
        enqueue("oops", code = 500)
        val result = syncer.sync()
        assertIs<SyncResult.Failed>(result)
        assertEquals(SyncFailure.SERVER, result.reason)
        assertEquals(1, db.count())
        assertEquals(1L, db.cursor())
        // next attempt resumes from cursor 1
        enqueue(json(row("b", 2), cursor = 2))
        assertIs<SyncResult.Synced>(syncer.sync())
        server.takeRequest(); server.takeRequest()
        assertEquals("/api/collection/changes?cursor=1&limit=500", server.takeRequest().path)
        assertEquals(2, db.count())
    }

    @Test
    fun anUnauthorizedAnswerIsReportedAsSuchAndChangesNothing() = runBlocking {
        enqueue("""{"detail":"nope"}""", code = 401)
        val result = syncer.sync() as SyncResult.Failed
        assertEquals(SyncFailure.UNAUTHORIZED, result.reason)
        assertEquals(0, db.count())
    }

    @Test
    fun noConnectionIsReportedAsOffline() = runBlocking {
        server.shutdown()
        val result = syncer.sync() as SyncResult.Failed
        assertEquals(SyncFailure.OFFLINE, result.reason)
    }

    @Test
    fun malformedJsonIsAFailureNotACrash() = runBlocking {
        enqueue("""{"items":"not a list"}""")
        val result = syncer.sync() as SyncResult.Failed
        assertEquals(SyncFailure.BAD_RESPONSE, result.reason)
        assertEquals(0, db.count())
    }

    @Test
    fun unknownServerFieldsAreIgnored() = runBlocking {
        enqueue(json(row("a", 1, ""","brand_new_field":{"x":1}"""), cursor = 1))
        assertIs<SyncResult.Synced>(syncer.sync())
        assertEquals(1, db.count())
    }

    @Test
    fun aFullResyncClearsAndRefetchesFromZero() = runBlocking {
        enqueue(json(row("old", 1), cursor = 1))
        syncer.sync()
        server.takeRequest()
        enqueue(json(row("fresh", 7), cursor = 7))
        val result = syncer.fullResync() as SyncResult.Synced
        assertEquals("/api/collection/changes?cursor=0&limit=500", server.takeRequest().path)
        assertEquals(listOf("fresh"), db.items(SyncedSort.NEWEST).map { it.id })
        assertTrue(result.rows == 1)
    }

    @Test
    fun aFullResyncThatFailsKeepsTheOldCache() = runBlocking {
        enqueue(json(row("old", 1), cursor = 1))
        syncer.sync()
        enqueue("boom", code = 500)
        assertIs<SyncResult.Failed>(syncer.fullResync())
        assertEquals(listOf("old"), db.items(SyncedSort.NEWEST).map { it.id })
        assertEquals(1L, db.cursor())
    }

    @Test
    fun signedOutWipesTheCacheAndMakesNoRequest() = runBlocking {
        enqueue(json(row("a", 1), cursor = 1))
        syncer.sync()
        server.takeRequest()
        val signedOut = CollectionSyncer(rebuildApi(), db, owner = { null })
        val result = signedOut.sync() as SyncResult.Failed
        assertEquals(SyncFailure.UNAUTHORIZED, result.reason)
        assertEquals(0, db.count())
        assertEquals(1, server.requestCount)
    }

    @Test
    fun aDifferentAccountStartsFromScratch() = runBlocking {
        enqueue(json(row("mine", 5), cursor = 5))
        syncer.sync()
        server.takeRequest()
        enqueue(json(row("theirs", 2), cursor = 2))
        val other = CollectionSyncer(rebuildApi(), db, owner = { "someone-else" })
        other.sync()
        // asked from cursor 0 again, and the first account's rows are gone
        assertEquals("/api/collection/changes?cursor=0&limit=500", server.takeRequest().path)
        assertEquals(listOf("theirs"), db.items(SyncedSort.NEWEST).map { it.id })
    }

    private fun rebuildApi(): CollectionChangesApi = Retrofit.Builder()
        .baseUrl(server.url("/"))
        .client(OkHttpClient())
        .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType()))
        .build()
        .create(CollectionChangesApi::class.java)

    @Test
    fun aTurnedOffAccountIsReportedAsDisabled() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(403).setHeader("Content-Type", "application/json")
            .setBody("""{"detail":{"code":"collection_sync_disabled","mode":"off"}}"""))
        val result = syncer.sync() as SyncResult.Failed
        assertEquals(SyncFailure.DISABLED, result.reason)
        assertEquals(0, db.count())
    }

    /** Recently deleted's error state names the last successful sync (DESIGN.md, Recently deleted, States). */
    @Test
    fun aSuccessfulSyncRecordsWhenAndAFailureKeepsTheLastTime() = runBlocking {
        var now = 1_790_000_000_000L
        val timed = CollectionSyncer(rebuildApi(), db, clock = { now })
        kotlin.test.assertNull(db.lastSyncedEpochMs())
        enqueue(json(row("a", 1), cursor = 1))
        timed.sync()
        assertEquals(1_790_000_000_000L, db.lastSyncedEpochMs())
        now += 60_000
        enqueue("""{"detail":"down"}""", code = 503)
        assertIs<SyncResult.Failed>(timed.sync())
        assertEquals(1_790_000_000_000L, db.lastSyncedEpochMs())
        // A cache wiped for another account forgets it.
        db.ensureOwner("someone-else")
        kotlin.test.assertNull(db.lastSyncedEpochMs())
    }
}
