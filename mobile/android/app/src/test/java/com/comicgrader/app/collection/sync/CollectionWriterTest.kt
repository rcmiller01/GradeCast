package com.comicgrader.app.collection.sync

import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.network.comicGraderJson
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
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
 * Phase 3, phone side (mobile/wire_contract_v1.md, "Collection change feed"): changes made on the phone are applied to
 * the cache at once, queued in an outbox, and sent to POST api/collection/ops. Written before the implementation.
 */
@RunWith(AndroidJUnit4::class)
class CollectionWriterTest {
    private lateinit var server: MockWebServer
    private lateinit var db: SyncedCollectionDb
    private lateinit var writer: CollectionWriter
    private var clockMs = 1_790_000_000_000L

    @Before
    fun start() {
        server = MockWebServer().also { it.start() }
        db = SyncedCollectionDb(ApplicationProvider.getApplicationContext(), name = null)
        writer = CollectionWriter(db, opsApi(), clock = { clockMs }, newOpId = counter())
    }

    @After
    fun stop() {
        db.close()
        runCatching { server.shutdown() }
    }

    private fun counter(): () -> String {
        var n = 0
        return { "op-${++n}" }
    }

    private fun opsApi(): CollectionOpsApi = Retrofit.Builder()
        .baseUrl(server.url("/"))
        .client(OkHttpClient())
        .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType()))
        .build()
        .create(CollectionOpsApi::class.java)

    private fun seed(vararg ids: String) = db.applyPage(
        CollectionChangesResponse(
            items = ids.mapIndexed { i, id ->
                ServerCollectionItem(id = id, title = "Book $id", issueNumber = "1", grade = 8.0, changeSeq = (i + 1).toLong(), notes = "orig")
            },
            cursor = ids.size.toLong(),
        ),
    )

    private fun reply(vararg results: String, code: Int = 200) =
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json")
            .setBody("""{"results":[${results.joinToString(",")}]}"""))

    private fun applied(opId: String, item: String = "") =
        """{"op_id":"$opId","status":"applied"${if (item.isEmpty()) "" else ",\"item\":$item"}}"""

    private fun serverRow(id: String, seq: Long, notes: String? = "orig", deletedAt: String? = null) =
        """{"id":"$id","title":"Book $id","issue_number":"1","grade":8.0,"change_seq":$seq,"notes":${notes?.let { "\"$it\"" } ?: "null"},"deleted_at":${deletedAt?.let { "\"$it\"" } ?: "null"}}"""

    private fun live() = db.items(SyncedSort.NEWEST).map { it.id }.sorted()
    private fun requestOps(): JsonArray = comicGraderJson.parseToJsonElement(server.takeRequest().body.readUtf8()).jsonObject["ops"]!!.jsonArray

    // ---------------------------------------------------------------- optimistic changes and the queue

    @Test
    fun deleteIsAppliedToTheCacheAtOnceAndQueued() {
        seed("a", "b")
        writer.delete(listOf("a"))
        assertEquals(listOf("b"), live())
        assertEquals(listOf("a"), db.deleted().map { it.id })
        assertEquals(1, writer.pendingCount())
    }

    @Test
    fun deletingSomethingNotThereOrAlreadyDeletedQueuesNothing() {
        seed("a")
        writer.delete(listOf("zzz"))
        writer.delete(listOf("a"))
        writer.delete(listOf("a"))
        assertEquals(1, writer.pendingCount())
    }

    @Test
    fun restoreBringsTheComicBackAndQueues() {
        seed("a")
        writer.delete(listOf("a"))
        writer.restore(listOf("a"))
        assertEquals(listOf("a"), live())
        assertEquals(2, writer.pendingCount())
    }

    @Test
    fun restoringALiveComicQueuesNothing() {
        seed("a")
        writer.restore(listOf("a"))
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun purgeRemovesOnlyComicsInRecentlyDeleted() {
        seed("a", "b")
        writer.delete(listOf("a"))
        writer.purge(listOf("a", "b"))
        assertEquals(listOf("b"), live())
        assertNull(db.get("a"))
        assertEquals(2, writer.pendingCount()) // the delete and one purge op
    }

    @Test
    fun emptyRemovesEveryDeletedComic() {
        seed("a", "b", "c")
        writer.delete(listOf("a", "b"))
        writer.empty()
        assertTrue(db.deleted().isEmpty())
        assertEquals(listOf("c"), live())
    }

    @Test
    fun emptyWithNothingDeletedQueuesNothing() {
        seed("a")
        writer.empty()
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun editShowsTheNewValuesAtOnce() {
        seed("a")
        writer.edit("a", EditFields(notes = "signed", purchasePrice = 12.5, location = "Box 4", tags = listOf("key"), state = "owned"))
        val item = db.get("a")!!
        assertEquals("signed", item.notes)
        assertEquals(12.5, item.purchasePrice)
        assertEquals("Box 4", item.location)
        assertEquals(listOf("key"), item.tags)
        assertEquals(1, writer.pendingCount())
    }

    @Test
    fun anEditThatChangesNothingQueuesNothing() {
        seed("a")
        writer.edit("a", EditFields())
        writer.edit("a", EditFields(notes = "orig"))
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun editingADeletedOrMissingComicIsRefusedLocally() {
        seed("a")
        writer.delete(listOf("a"))
        assertFalse(writer.edit("a", EditFields(notes = "x")))
        assertFalse(writer.edit("zzz", EditFields(notes = "x")))
        assertEquals(1, writer.pendingCount())
    }

    @Test
    fun clearingAFieldIsAnEdit() {
        seed("a")
        writer.edit("a", EditFields(notes = ""))
        assertEquals(null, db.get("a")!!.notes)
        // an empty string clears the note on the node too
        reply(applied("op-1"))
        runBlocking { writer.flush() }
        assertEquals(JsonObject(mapOf("notes" to kotlinx.serialization.json.JsonNull)), requestOps()[0].jsonObject["fields"])
    }

    // --------------------------------------------------------------------------------- sending

    @Test
    fun flushSendsTheQueuedOpsInOrderWithTheirIds() = runBlocking<Unit> {
        seed("a", "b")
        writer.delete(listOf("a"))
        writer.edit("b", EditFields(notes = "n"))
        reply(applied("op-1"), applied("op-2"))
        writer.flush()
        val ops = requestOps()
        assertEquals(listOf("op-1", "op-2"), ops.map { it.jsonObject["op_id"]!!.jsonPrimitive.content })
        assertEquals("delete", ops[0].jsonObject["type"]!!.jsonPrimitive.content)
        assertEquals("a", ops[0].jsonObject["item_id"]!!.jsonPrimitive.content)
        assertEquals("edit", ops[1].jsonObject["type"]!!.jsonPrimitive.content)
        assertEquals("n", ops[1].jsonObject["fields"]!!.jsonObject["notes"]!!.jsonPrimitive.content)
        assertNotNull(ops[1].jsonObject["edited_at"])
    }

    @Test
    fun editedAtIsWhenTheUserMadeTheEditNotWhenItWasSent() = runBlocking<Unit> {
        seed("a")
        clockMs = 1_790_000_000_000L
        writer.edit("a", EditFields(notes = "n"))
        clockMs += 3_600_000
        reply(applied("op-1"))
        writer.flush()
        val sent = requestOps()[0].jsonObject["edited_at"]!!.jsonPrimitive.content
        assertEquals(java.time.Instant.ofEpochMilli(1_790_000_000_000L).toString(), java.time.Instant.parse(sent).toString())
    }

    @Test
    fun appliedOpsLeaveTheQueueAndTheReturnedRowReplacesTheCachedOne() = runBlocking<Unit> {
        seed("a")
        writer.edit("a", EditFields(notes = "mine"))
        reply(applied("op-1", serverRow("a", 9, notes = "mine")))
        val result = writer.flush()
        assertIs<FlushResult.Done>(result)
        assertEquals(0, writer.pendingCount())
        assertEquals(9L, db.get("a")!!.changeSeq)
        assertEquals("mine", db.get("a")!!.notes)
    }

    @Test
    fun aDuplicateAnswerAlsoClearsTheOp() = runBlocking<Unit> {
        seed("a")
        writer.delete(listOf("a"))
        reply("""{"op_id":"op-1","status":"duplicate"}""")
        writer.flush()
        assertEquals(0, writer.pendingCount())
        assertEquals(listOf("a"), db.deleted().map { it.id })
    }

    @Test
    fun aRejectedEditIsRevertedAndExplained() = runBlocking<Unit> {
        seed("a")
        writer.edit("a", EditFields(notes = "nope"))
        reply("""{"op_id":"op-1","status":"rejected","reason":"deleted"}""")
        val done = writer.flush() as FlushResult.Done
        assertEquals(0, writer.pendingCount())
        assertEquals("orig", db.get("a")!!.notes)
        assertEquals(1, done.notices.size)
        assertEquals("a", done.notices[0].itemId)
        assertTrue(done.notices[0].message.contains("deleted"))
    }

    @Test
    fun aRejectedDeleteBringsTheComicBack() = runBlocking<Unit> {
        seed("a")
        writer.delete(listOf("a"))
        reply("""{"op_id":"op-1","status":"rejected","reason":"server_error"}""")
        writer.flush()
        assertEquals(listOf("a"), live())
    }

    @Test
    fun aNewerEditElsewhereWinsAndTheUserIsToldSo() = runBlocking<Unit> {
        seed("a")
        writer.edit("a", EditFields(notes = "my older text"))
        reply("""{"op_id":"op-1","status":"applied","ignored_fields":["notes"],"item":${serverRow("a", 7, notes = "their newer text")}}""")
        val done = writer.flush() as FlushResult.Done
        assertEquals("their newer text", db.get("a")!!.notes)
        assertEquals(7L, db.get("a")!!.changeSeq)
        assertEquals(1, done.notices.size)
        assertTrue(done.notices[0].message.contains("updated elsewhere", ignoreCase = true))
        assertTrue(done.notices[0].message.contains("notes", ignoreCase = true))
    }

    @Test
    fun aNotFoundDeleteIsLeftDeletedButANotFoundEditIsReverted() = runBlocking<Unit> {
        seed("a", "b")
        writer.delete(listOf("a"))
        writer.edit("b", EditFields(notes = "x"))
        reply("""{"op_id":"op-1","status":"not_found"}""", """{"op_id":"op-2","status":"not_found"}""")
        writer.flush()
        assertEquals(listOf("a"), db.deleted().map { it.id })
        assertEquals("orig", db.get("b")!!.notes)
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun aRejectedPurgeBringsTheRowBackIntoRecentlyDeleted() = runBlocking<Unit> {
        seed("a")
        writer.delete(listOf("a"))
        writer.purge(listOf("a"))
        reply(applied("op-1"), """{"op_id":"op-2","status":"rejected","reason":"server_error"}""")
        writer.flush()
        assertEquals(listOf("a"), db.deleted().map { it.id })
    }

    // ---------------------------------------------------------------------------- failures and retries

    @Test
    fun noConnectionKeepsEverythingQueuedAndCountsTheAttempt() = runBlocking<Unit> {
        seed("a")
        writer.delete(listOf("a"))
        server.shutdown()
        val result = writer.flush()
        assertIs<FlushResult.Failed>(result)
        assertEquals(SyncFailure.OFFLINE, result.reason)
        assertEquals(1, writer.pendingCount())
        assertEquals(listOf("a"), db.deleted().map { it.id })
        assertEquals(1, writer.pending().single().attempts)
    }

    @Test
    fun theRetryReusesTheSameOpIdSoTheNodeCanTellItIsTheSameRequest() = runBlocking<Unit> {
        seed("a")
        writer.delete(listOf("a"))
        server.enqueue(MockResponse().setResponseCode(500))
        assertIs<FlushResult.Failed>(writer.flush())
        reply(applied("op-1"))
        assertIs<FlushResult.Done>(writer.flush())
        server.takeRequest()
        assertEquals("op-1", requestOps()[0].jsonObject["op_id"]!!.jsonPrimitive.content)
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun anUnauthorizedAnswerStopsAndKeepsTheQueue() = runBlocking<Unit> {
        seed("a")
        writer.delete(listOf("a"))
        server.enqueue(MockResponse().setResponseCode(401).setBody("{}"))
        val result = writer.flush() as FlushResult.Failed
        assertEquals(SyncFailure.UNAUTHORIZED, result.reason)
        assertEquals(1, writer.pendingCount())
    }

    @Test
    fun anOpMissingFromTheAnswerStaysQueued() = runBlocking<Unit> {
        seed("a", "b")
        writer.delete(listOf("a"))
        writer.delete(listOf("b"))
        reply(applied("op-1"))
        writer.flush()
        assertEquals(listOf("op-2"), writer.pending().map { it.opId })
    }

    @Test
    fun largeQueuesAreSentInBatchesOfAHundred() = runBlocking<Unit> {
        val ids = (1..250).map { "id$it" }
        seed(*ids.toTypedArray())
        ids.forEach { writer.delete(listOf(it)) }
        repeat(3) { batch ->
            val from = batch * 100 + 1
            val to = minOf(from + 99, 250)
            reply(*(from..to).map { applied("op-$it") }.toTypedArray())
        }
        val result = writer.flush() as FlushResult.Done
        assertEquals(3, server.requestCount)
        assertEquals(0, writer.pendingCount())
        assertEquals(250, result.sent)
    }

    @Test
    fun flushWithNothingQueuedMakesNoRequest() = runBlocking<Unit> {
        val result = writer.flush()
        assertIs<FlushResult.Done>(result)
        assertEquals(0, server.requestCount)
    }

    // ------------------------------------------------------------------------- pulling while changes wait

    @Test
    fun aPulledRowDoesNotUndoAWaitingEdit() {
        seed("a")
        writer.edit("a", EditFields(notes = "my edit"))
        db.applyPage(CollectionChangesResponse(items = listOf(
            ServerCollectionItem(id = "a", title = "Book a", issueNumber = "1", grade = 9.0, notes = "server text", changeSeq = 20),
        ), cursor = 20))
        val item = db.get("a")!!
        assertEquals(9.0, item.grade)            // the node's fields come through
        assertEquals("my edit", item.notes)      // the waiting edit stays on top
        assertEquals(20L, item.changeSeq)
    }

    @Test
    fun aPulledRowDoesNotResurrectAComicWaitingToBeDeleted() {
        seed("a")
        writer.delete(listOf("a"))
        db.applyPage(CollectionChangesResponse(items = listOf(
            ServerCollectionItem(id = "a", title = "Book a", issueNumber = "1", grade = 9.0, changeSeq = 20),
        ), cursor = 20))
        assertTrue(db.get("a")!!.isDeleted)
    }

    // ------------------------------------------------------------------------------ durability and owner

    @Test
    fun theQueueSurvivesReopeningTheDatabase() {
        val context = ApplicationProvider.getApplicationContext<android.content.Context>()
        val name = "outbox_test_${System.nanoTime()}.db"
        val first = SyncedCollectionDb(context, name)
        first.applyPage(CollectionChangesResponse(items = listOf(ServerCollectionItem(id = "a", title = "A", changeSeq = 1)), cursor = 1))
        CollectionWriter(first, opsApi(), newOpId = { "durable-1" }).delete(listOf("a"))
        first.close()
        val second = SyncedCollectionDb(context, name)
        assertEquals(listOf("durable-1"), CollectionWriter(second, opsApi()).pending().map { it.opId })
        assertTrue(second.get("a")!!.isDeleted)
        second.close()
        context.deleteDatabase(name)
    }

    @Test
    fun anAccountChangeDropsTheOldAccountsQueue() {
        db.ensureOwner("user-1")
        seed("a")
        writer.delete(listOf("a"))
        assertTrue(db.ensureOwner("user-2"))
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun aVersionOneCacheUpgradesWithoutLosingItsRows() {
        val context = ApplicationProvider.getApplicationContext<android.content.Context>()
        val name = "v1_cache_${System.nanoTime()}.db"
        val path = context.getDatabasePath(name)
        path.parentFile?.mkdirs()
        val raw = android.database.sqlite.SQLiteDatabase.openOrCreateDatabase(path, null)
        raw.execSQL(
            """CREATE TABLE collection_item (
                id TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL, issue_number TEXT, publisher TEXT, year INTEGER,
                gcd_issue_id INTEGER, state TEXT NOT NULL, grade REAL, grade_source TEXT, fmv_value REAL,
                fmv_last_updated TEXT, purchase_price REAL, notes TEXT, job_id TEXT, capture_submission_id TEXT,
                primary_character TEXT, created_at TEXT, updated_at TEXT, deleted_at TEXT, change_seq INTEGER NOT NULL)""",
        )
        raw.execSQL("CREATE TABLE sync_state (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)")
        raw.execSQL("INSERT INTO collection_item (id,title,state,change_seq) VALUES ('old','Old Book','owned',4)")
        raw.execSQL("INSERT INTO sync_state VALUES ('cursor','4')")
        raw.version = 1
        raw.close()
        val upgraded = SyncedCollectionDb(context, name)
        assertEquals("Old Book", upgraded.get("old")?.title)
        assertEquals(4L, upgraded.cursor())
        CollectionWriter(upgraded, opsApi()).delete(listOf("old"))
        assertEquals(1, CollectionWriter(upgraded, opsApi()).pendingCount())
        upgraded.close()
        context.deleteDatabase(name)
    }

    // ------------------------------------------------------------------------------ sync and send together

    @Test
    fun theCoordinatorSendsFirstThenPullsAndSkipsThePullIfSendingFailed() = runBlocking<Unit> {
        seed("a")
        writer.delete(listOf("a"))
        val changesApi = Retrofit.Builder().baseUrl(server.url("/")).client(OkHttpClient())
            .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType())).build()
            .create(CollectionChangesApi::class.java)
        val coordinator = CollectionSyncCoordinator(writer, CollectionSyncer(changesApi, db))
        server.enqueue(MockResponse().setResponseCode(500))
        val failed = coordinator.syncAll()
        assertTrue(failed.sendFailure != null && failed.pull == null)
        assertEquals(1, server.requestCount)

        reply(applied("op-1"))
        server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setBody("""{"items":[],"purged":[],"cursor":9,"has_more":false}"""))
        val ok = coordinator.syncAll()
        assertTrue(ok.sendFailure == null && ok.pull is SyncResult.Synced)
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun aTurnedOffAccountIsReportedAsDisabledNotAsSignedOut() = runBlocking<Unit> {
        seed("a")
        writer.delete(listOf("a"))
        server.enqueue(MockResponse().setResponseCode(403).setHeader("Content-Type", "application/json")
            .setBody("""{"detail":{"code":"collection_sync_disabled","mode":"off"}}"""))
        val result = writer.flush() as FlushResult.Failed
        assertEquals(SyncFailure.DISABLED, result.reason)
        assertEquals(1, writer.pendingCount()) // the change waits; nothing is lost
    }

    @Test
    fun anyOtherForbiddenAnswerStillMeansSignInAgain() = runBlocking<Unit> {
        seed("a")
        writer.delete(listOf("a"))
        server.enqueue(MockResponse().setResponseCode(403).setBody("""{"detail":"nope"}"""))
        assertEquals(SyncFailure.UNAUTHORIZED, (writer.flush() as FlushResult.Failed).reason)
    }
}
