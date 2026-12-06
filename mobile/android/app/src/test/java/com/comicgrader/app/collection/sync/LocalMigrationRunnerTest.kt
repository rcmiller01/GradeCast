package com.comicgrader.app.collection.sync

import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.CollectionStore
import com.comicgrader.app.collection.ComicIdentity
import com.comicgrader.app.network.comicGraderJson
import java.io.File
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory

/**
 * The one-time move of the phone's old local collection onto the synced one (plan section 6c), now that the node can create
 * a comic with a client-chosen id and accept an original delete date. Written before the implementation.
 */
@RunWith(AndroidJUnit4::class)
class LocalMigrationRunnerTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private lateinit var server: MockWebServer
    private lateinit var db: SyncedCollectionDb
    private lateinit var writer: CollectionWriter
    private lateinit var localFile: File
    private lateinit var local: CollectionStore
    private val seen = mutableListOf<String>() // every op_id the node received, in order
    private val requests = mutableListOf<List<kotlinx.serialization.json.JsonObject>>()
    private var failNext = 0
    private var rejectCreates = false
    private var clock = 1_790_000_000_000L

    @Before
    fun start() {
        server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (failNext > 0) { failNext--; return MockResponse().setResponseCode(500) }
                val ops = comicGraderJson.parseToJsonElement(request.body.readUtf8()).jsonObject["ops"]!!.jsonArray.map { it.jsonObject }
                requests += ops
                val results = ops.map { op ->
                    val id = op["op_id"]!!.jsonPrimitive.content
                    seen += id
                    val type = op["type"]!!.jsonPrimitive.content
                    if (type == "create" && rejectCreates) """{"op_id":"$id","status":"rejected","reason":"invalid_value"}"""
                    else if (type == "create") {
                        val item = op["item_id"]!!.jsonPrimitive.content
                        val f = op["fields"]!!.jsonObject
                        val deleted = f["deleted_at"]?.jsonPrimitive?.content
                        """{"op_id":"$id","status":"applied","item":{"id":"$item","title":"${f["title"]!!.jsonPrimitive.content}","change_seq":${100 + seen.size},"deleted_at":${deleted?.let { "\"$it\"" } ?: "null"}}}"""
                    } else if (type == "delete") {
                        val item = op["item_id"]!!.jsonPrimitive.content
                        """{"op_id":"$id","status":"applied","item":{"id":"$item","title":"x","change_seq":${100 + seen.size},"deleted_at":"${op["deleted_at"]?.jsonPrimitive?.content ?: op["fields"]?.jsonObject?.get("deleted_at")?.jsonPrimitive?.content ?: "2026-10-09T00:00:00+00:00"}"}}"""
                    } else """{"op_id":"$id","status":"applied"}"""
                }
                return MockResponse().setHeader("Content-Type", "application/json").setBody("""{"results":[${results.joinToString(",")}]}""")
            }
        }
        server.start()
        db = SyncedCollectionDb(ApplicationProvider.getApplicationContext(), name = null)
        var n = 0
        writer = CollectionWriter(db, opsApi(), clock = { clock }, newOpId = { "op-${++n}" })
        localFile = tmp.root.resolve("collection.json")
        local = CollectionStore(backingFile = localFile, clock = { 1_780_000_000_000L })
    }

    @After
    fun stop() {
        db.close()
        runCatching { server.shutdown() }
    }

    private fun opsApi(): CollectionOpsApi = Retrofit.Builder().baseUrl(server.url("/")).client(OkHttpClient())
        .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType())).build()
        .create(CollectionOpsApi::class.java)

    private fun runner() = LocalCollectionMigrationRunner(local, localFile, db, writer)

    private fun serverRows(vararg rows: ServerCollectionItem) = db.applyPage(CollectionChangesResponse(items = rows.toList(), cursor = 50))

    private val pullOk: suspend () -> SyncResult = { SyncResult.Synced(1, 0) }
    private val flush: suspend () -> FlushResult = { writer.flush() }

    private fun accept(comicId: String, title: String? = "Hulk", issue: String? = "181", grade: String = "9.4", provenance: String = "Graded") =
        local.accept(comicId, grade, provenance, 1.0, id = "local-$comicId", identity = ComicIdentity(title, issue, "Marvel", 1974))

    private fun run(r: LocalCollectionMigrationRunner = runner()) = runBlocking { r.run(pullOk, flush) }

    // ----------------------------------------------------------------------------------- nothing to do

    @Test
    fun anEmptyLocalCollectionIsDoneAtOnceWithNoBackupAndNoRequests() {
        val out = run()
        assertIs<MigrationOutcome.NotNeeded>(out)
        assertEquals(0, server.requestCount)
        assertFalse(File(localFile.path + ".pre_sync").exists())
        assertEquals("done", db.migrationState())
    }

    @Test
    fun onceDoneItNeverRunsAgain() {
        accept("job-1")
        serverRows(ServerCollectionItem(id = "s1", title = "Hulk", jobId = "job-1", changeSeq = 1))
        run()
        server.requestCount.let { before ->
            assertIs<MigrationOutcome.NotNeeded>(run())
            assertEquals(before, server.requestCount)
        }
    }

    // ---------------------------------------------------------------------------------------- backup

    @Test
    fun theOldFileIsBackedUpByteForByteBeforeAnythingElseAndNeverOverwritten() {
        accept("job-1")
        val original = localFile.readBytes()
        run()
        val backup = File(localFile.path + ".pre_sync")
        assertTrue(backup.exists())
        assertTrue(original.contentEquals(backup.readBytes()))
        // a second collection file later does not clobber the first backup
        localFile.writeText("[]")
        db.setMigrationState("not_started")
        run(LocalCollectionMigrationRunner(CollectionStore(backingFile = localFile), localFile, db, writer))
        assertTrue(original.contentEquals(backup.readBytes()))
    }

    // ---------------------------------------------------------------------------------------- matching

    @Test
    fun aRecordTheNodeAlreadyHasIsMatchedAndNothingIsSent() {
        accept("job-1")
        serverRows(ServerCollectionItem(id = "s1", title = "Hulk", jobId = "job-1", changeSeq = 1))
        val out = run() as MigrationOutcome.Done
        assertEquals(1, out.matched)
        assertEquals(0, out.uploaded)
        assertEquals(0, server.requestCount)
        assertEquals("done", db.migrationState())
    }

    @Test
    fun aRecordTheNodeLacksIsUploadedOnceWithADeterministicIdAndItsOriginalDetails() {
        val item = accept("job-9", title = "Batman", issue = "423", grade = "8.5", provenance = "Graded, user-adjusted")
        val out = run() as MigrationOutcome.Done
        assertEquals(1, out.uploaded)
        val id = LocalCollectionMigrator.uploadId(item)
        val op = requests.single().single()
        assertEquals("create", op["type"]!!.jsonPrimitive.content)
        assertEquals(id, op["item_id"]!!.jsonPrimitive.content)
        val f = op["fields"]!!.jsonObject
        assertEquals("Batman", f["title"]!!.jsonPrimitive.content)
        assertEquals("423", f["issue_number"]!!.jsonPrimitive.content)
        assertEquals("8.5", f["grade"]!!.jsonPrimitive.content)
        assertEquals("manual", f["grade_source"]!!.jsonPrimitive.content)
        assertEquals("job-9", f["comic_id"]!!.jsonPrimitive.content)
        assertEquals(java.time.Instant.ofEpochMilli(1_780_000_000_000L).toString(), java.time.Instant.parse(f["created_at"]!!.jsonPrimitive.content).toString())
        assertNotNull(db.get(id))
    }

    @Test
    fun provenanceWordingMapsToTheNodesGradeSourceAndUnknownWordingSendsNoGrade() {
        accept("a", provenance = "Graded")
        accept("b", provenance = "Certified")
        accept("c", provenance = "Provenance unknown")
        accept("d", grade = "Not graded")
        run()
        val byComic = requests.flatten().associateBy { it["fields"]!!.jsonObject["comic_id"]!!.jsonPrimitive.content }
        assertEquals("ai_premium", byComic["a"]!!["fields"]!!.jsonObject["grade_source"]!!.jsonPrimitive.content)
        assertEquals("certified", byComic["b"]!!["fields"]!!.jsonObject["grade_source"]!!.jsonPrimitive.content)
        assertNull(byComic["c"]!!["fields"]!!.jsonObject["grade"])
        assertNull(byComic["d"]!!["fields"]!!.jsonObject["grade"])
    }

    @Test
    fun aRecordWithNoTitleIsUploadedUnderItsComicId() {
        accept("job-77", title = null, issue = null)
        run()
        assertEquals("job-77", requests.single().single()["fields"]!!.jsonObject["title"]!!.jsonPrimitive.content)
    }

    @Test
    fun aTitleOnlyLookalikeIsNotMergedOrUploadedItGoesToReview() {
        accept("job-1")
        serverRows(ServerCollectionItem(id = "s1", title = "Hulk", issueNumber = "181", publisher = "Marvel", year = 1974, jobId = "someone-else", changeSeq = 1))
        val out = run() as MigrationOutcome.Done
        assertEquals(0, out.uploaded)
        assertEquals(1, out.review.size)
        assertEquals(listOf("s1"), out.review.single().candidateServerIds)
        assertEquals(0, server.requestCount)
        assertEquals(1, runner().reviewList().size)
    }

    // ----------------------------------------------------------------------------------------- deletes

    @Test
    fun aComicDeletedOnThePhoneArrivesDeletedWithItsOriginalDate() {
        accept("job-5")
        local.delete(listOf("local-job-5"))
        val deletedAt = local.deleted().single().deletedAtEpochMs!!
        run()
        val f = requests.single().single()["fields"]!!.jsonObject
        assertEquals(java.time.Instant.ofEpochMilli(deletedAt).toString(), java.time.Instant.parse(f["deleted_at"]!!.jsonPrimitive.content).toString())
        assertTrue(db.get(LocalCollectionMigrator.uploadId(local.deleted().single()))!!.isDeleted)
    }

    @Test
    fun aMatchedComicDeletedOnThePhoneIsDeletedOnTheNodeWithTheOriginalDate() {
        accept("job-5")
        local.delete(listOf("local-job-5"))
        val deletedAt = local.deleted().single().deletedAtEpochMs!!
        serverRows(ServerCollectionItem(id = "s5", title = "Hulk", jobId = "job-5", changeSeq = 1))
        run()
        val op = requests.single().single()
        assertEquals("delete", op["type"]!!.jsonPrimitive.content)
        assertEquals("s5", op["item_id"]!!.jsonPrimitive.content)
        assertEquals(java.time.Instant.ofEpochMilli(deletedAt).toString(), java.time.Instant.parse(op["deleted_at"]!!.jsonPrimitive.content).toString())
    }

    @Test
    fun aMatchedComicAlreadyDeletedOnTheNodeIsLeftAlone() {
        accept("job-5")
        local.delete(listOf("local-job-5"))
        serverRows(ServerCollectionItem(id = "s5", title = "Hulk", jobId = "job-5", deletedAt = "2026-10-01T00:00:00+00:00", changeSeq = 1))
        run()
        assertEquals(0, server.requestCount)
    }

    // ------------------------------------------------------------------- failing safely and resuming

    @Test
    fun aFailedSendLeavesTheMigrationRunningAndTheNextRunFinishesWithoutDuplicates() {
        accept("a"); accept("b")
        failNext = 1
        val first = run()
        assertIs<MigrationOutcome.Waiting>(first)
        assertEquals("running", db.migrationState())
        assertEquals(2, writer.pendingCount())
        val second = run() as MigrationOutcome.Done
        assertEquals(2, second.matched + second.uploaded)
        assertEquals(2, seen.distinct().size)
        assertEquals(seen.size, seen.distinct().size) // each op reached the node once after the failure
        assertEquals("done", db.migrationState())
    }

    @Test
    fun aRunInterruptedAfterQueueingDoesNotQueueTheSameComicsAgain() {
        accept("a"); accept("b")
        // first run: pull works but the app dies before sending (simulated by a flush that does nothing)
        runBlocking { runner().run(pullOk) { FlushResult.Failed(SyncFailure.OFFLINE) } }
        assertEquals(2, writer.pendingCount())
        runBlocking { runner().run(pullOk) { FlushResult.Failed(SyncFailure.OFFLINE) } }
        assertEquals(2, writer.pendingCount())
        val out = run() as MigrationOutcome.Done
        assertEquals(2, out.matched + out.uploaded)
        assertEquals(0, out.review.size)
    }

    @Test
    fun aFailedPullQueuesNothingAndLeavesTheOldCollectionAlone() {
        accept("a")
        val out = runBlocking { runner().run({ SyncResult.Failed(SyncFailure.OFFLINE) }, flush) }
        assertIs<MigrationOutcome.Waiting>(out)
        assertEquals(0, writer.pendingCount())
        assertEquals(1, local.items().size)
        assertTrue(db.migrationState() != "done")
    }

    @Test
    fun ifTheNodeRefusesARecordTheMigrationFailsLoudlyAndTheOldCollectionIsKept() {
        accept("a")
        rejectCreates = true
        val out = run()
        assertIs<MigrationOutcome.Failed>(out)
        assertEquals("failed", db.migrationState())
        assertEquals(1, local.items().size)
        assertTrue(File(localFile.path + ".pre_sync").exists())
    }

    @Test
    fun theCountsReconcile() {
        accept("m"); accept("u"); accept("r")
        serverRows(
            ServerCollectionItem(id = "s-m", title = "Hulk", jobId = "m", changeSeq = 1),
            ServerCollectionItem(id = "s-r", title = "Hulk", issueNumber = "181", publisher = "Marvel", year = 1974, jobId = "zzz", changeSeq = 2),
        )
        local.delete(listOf("local-u"))
        val out = run() as MigrationOutcome.Done
        assertEquals(3, out.matched + out.uploaded + out.review.size + 0)
        // m matched; u and r have no job-id twin: r matches s-r by identity (review) and u is the same identity too
        assertEquals(1, out.matched)
    }
}

@RunWith(AndroidJUnit4::class)
class WriterMigrationSupportTest {
    private lateinit var server: MockWebServer
    private lateinit var db: SyncedCollectionDb
    private var now = 1_790_000_000_000L

    @Before
    fun start() {
        server = MockWebServer().also { it.start() }
        db = SyncedCollectionDb(ApplicationProvider.getApplicationContext(), name = null)
    }

    @After
    fun stop() {
        db.close()
        runCatching { server.shutdown() }
    }

    private fun writer(stale: Long = CollectionWriter.DEFAULT_STALE_AFTER_MS) = CollectionWriter(
        db,
        Retrofit.Builder().baseUrl(server.url("/")).client(OkHttpClient())
            .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType())).build()
            .create(CollectionOpsApi::class.java),
        clock = { now }, staleAfterMs = stale,
    )

    private fun seed(vararg ids: String) = db.applyPage(
        CollectionChangesResponse(items = ids.mapIndexed { i, id -> ServerCollectionItem(id = id, title = "Book $id", changeSeq = (i + 1).toLong(), notes = "orig") }, cursor = ids.size.toLong()),
    )

    private fun reply(body: String) = server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setBody(body))

    @Test
    fun createAddsTheComicToTheCacheAtOnceAndQueuesIt() {
        val w = writer()
        assertTrue(w.create("11111111-1111-1111-1111-111111111111", CreateFields(title = "Hulk", issueNumber = "181", grade = 9.4, gradeSource = "ai_premium", comicId = "job-1")))
        val row = db.get("11111111-1111-1111-1111-111111111111")!!
        assertEquals("Hulk", row.title)
        assertEquals(9.4, row.grade)
        assertEquals(1, w.pendingCount())
    }

    @Test
    fun creatingTheSameIdTwiceQueuesOnce() {
        val w = writer()
        assertTrue(w.create("11111111-1111-1111-1111-111111111111", CreateFields(title = "Hulk")))
        assertFalse(w.create("11111111-1111-1111-1111-111111111111", CreateFields(title = "Hulk")))
        assertEquals(1, w.pendingCount())
    }

    @Test
    fun aRefusedCreateRemovesTheRowAgain() = runBlocking<Unit> {
        val w = writer()
        w.create("11111111-1111-1111-1111-111111111111", CreateFields(title = "Hulk"))
        reply("""{"results":[{"op_id":"${w.pending().single().opId}","status":"rejected","reason":"invalid_value"}]}""")
        w.flush()
        assertNull(db.get("11111111-1111-1111-1111-111111111111"))
    }

    @Test
    fun deleteCanCarryTheOriginalDate() {
        seed("a")
        val w = writer()
        w.delete(listOf("a"), deletedAtEpochMs = 1_700_000_000_000L)
        assertEquals(java.time.Instant.ofEpochMilli(1_700_000_000_000L).toString(), db.get("a")!!.deletedAt)
        assertEquals(java.time.Instant.ofEpochMilli(1_700_000_000_000L).toString(), w.pending().single().fields!!["deleted_at"]!!.jsonPrimitive.content)
    }

    // ------------------------------------------------------------------------------- 14-day rule

    @Test
    fun changesQueuedMoreThanFourteenDaysAgoAreDroppedUndoneAndReported() = runBlocking<Unit> {
        seed("a", "b")
        val w = writer()
        w.edit("a", EditFields(notes = "old note"))
        now += 15L * 24 * 3600 * 1000
        w.delete(listOf("b"))
        reply("""{"results":[{"op_id":"${w.pending().last().opId}","status":"applied"}]}""")
        val done = w.flush() as FlushResult.Done
        assertEquals("orig", db.get("a")!!.notes)            // the stale edit was undone
        assertTrue(db.get("b")!!.isDeleted)                  // the fresh delete went through
        assertEquals(0, w.pendingCount())
        assertEquals(1, server.requestCount)
        val body = comicGraderJson.parseToJsonElement(server.takeRequest().body.readUtf8()).jsonObject["ops"]!!.jsonArray
        assertEquals(1, body.size)                           // the stale op was never sent
        assertTrue(done.notices.any { it.message.contains("14 days") })
    }

    @Test
    fun aChangeJustInsideFourteenDaysIsStillSent() = runBlocking<Unit> {
        seed("a")
        val w = writer()
        w.delete(listOf("a"))
        now += 14L * 24 * 3600 * 1000 - 1000
        reply("""{"results":[{"op_id":"${w.pending().single().opId}","status":"applied"}]}""")
        val done = w.flush() as FlushResult.Done
        assertEquals(1, server.requestCount)
        assertTrue(done.notices.none { it.message.contains("14 days") })
    }

    @Test
    fun staleDeletesAreUndoneSoTheComicReappears() = runBlocking<Unit> {
        seed("a")
        val w = writer()
        w.delete(listOf("a"))
        now += 20L * 24 * 3600 * 1000
        w.flush()
        assertFalse(db.get("a")!!.isDeleted)
        assertEquals(0, server.requestCount)
    }
}
