package com.comicgrader.app.collection.sync

import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.CollectionStore
import com.comicgrader.app.collection.ComicIdentity
import com.comicgrader.app.network.comicGraderJson
import java.io.File
import kotlin.test.assertEquals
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
 * Resolving the lookalikes the migration set aside: for each, the person says "same comic" (nothing to upload) or "separate copy"
 * (upload it). Written before the implementation.
 */
@RunWith(AndroidJUnit4::class)
class MigrationReviewTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private lateinit var server: MockWebServer
    private lateinit var db: SyncedCollectionDb
    private lateinit var writer: CollectionWriter
    private lateinit var localFile: File
    private lateinit var local: CollectionStore
    private val sent = mutableListOf<kotlinx.serialization.json.JsonObject>()

    @Before
    fun start() {
        server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val ops = comicGraderJson.parseToJsonElement(request.body.readUtf8()).jsonObject["ops"]!!.jsonArray.map { it.jsonObject }
                sent += ops
                val results = ops.map { op ->
                    val id = op["op_id"]!!.jsonPrimitive.content
                    val item = op["item_id"]?.jsonPrimitive?.content ?: "x"
                    val title = op["fields"]?.jsonObject?.get("title")?.jsonPrimitive?.content ?: "x"
                    val deleted = op["deleted_at"]?.jsonPrimitive?.content ?: op["fields"]?.jsonObject?.get("deleted_at")?.jsonPrimitive?.content
                    """{"op_id":"$id","status":"applied","item":{"id":"$item","title":"$title","change_seq":${200 + sent.size},"deleted_at":${deleted?.let { "\"$it\"" } ?: "null"}}}"""
                }
                return MockResponse().setHeader("Content-Type", "application/json").setBody("""{"results":[${results.joinToString(",")}]}""")
            }
        }
        server.start()
        db = SyncedCollectionDb(ApplicationProvider.getApplicationContext(), name = null)
        var n = 0
        writer = CollectionWriter(db, api(), newOpId = { "op-${++n}" })
        localFile = tmp.root.resolve("collection.json")
        local = CollectionStore(backingFile = localFile, clock = { 1_780_000_000_000L })
    }

    @After
    fun stop() {
        db.close()
        runCatching { server.shutdown() }
    }

    private fun api(): CollectionOpsApi = Retrofit.Builder().baseUrl(server.url("/")).client(OkHttpClient())
        .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType())).build()
        .create(CollectionOpsApi::class.java)

    private fun runner() = LocalCollectionMigrationRunner(local, localFile, db, writer)

    /** Two lookalikes: a Hulk #181 and a Batman #423, each with a node twin that has a different job id. */
    private fun seedLookalikes(deleteBatman: Boolean = false) {
        local.accept("job-h", "7.5", "Graded", 1.0, id = "local-h", identity = ComicIdentity("Hulk", "181", "Marvel", 1974))
        local.accept("job-b", "8.5", "Graded", 1.0, id = "local-b", identity = ComicIdentity("Batman", "423", "DC", 1988))
        if (deleteBatman) local.delete(listOf("local-b"))
        db.applyPage(CollectionChangesResponse(items = listOf(
            ServerCollectionItem(id = "s-h", title = "Hulk", issueNumber = "181", publisher = "Marvel", year = 1974, grade = 7.5, jobId = "other-1", changeSeq = 1),
            ServerCollectionItem(id = "s-b", title = "Batman", issueNumber = "423", publisher = "DC", year = 1988, grade = 8.5, jobId = "other-2", changeSeq = 2),
        ), cursor = 2))
        runBlocking { runner().run({ SyncResult.Synced(0, 0) }, { writer.flush() }) }
    }

    @Test
    fun theEntriesPairEachSavedComicWithTheCollectionRowsItLooksLike() {
        seedLookalikes()
        val entries = runner().reviewEntries()
        assertEquals(2, entries.size)
        val hulk = entries.single { it.local.comicId == "job-h" }
        assertEquals("Hulk #181", hulk.local.title + " #" + hulk.local.issueNumber)
        assertEquals(listOf("s-h"), hulk.candidates.map { it.id })
    }

    @Test
    fun sameComicUploadsNothingAndLeavesTheReviewList() {
        seedLookalikes()
        val before = sent.size
        runner().resolveSame("local-h", "s-h")
        assertEquals(before, sent.size)
        assertEquals(0, writer.pendingCount())
        assertEquals(listOf("job-b"), runner().reviewEntries().map { it.local.comicId })
    }

    @Test
    fun sameComicThatWasDeletedOnThePhoneDeletesTheNodeRowWithTheOriginalDate() {
        seedLookalikes(deleteBatman = true)
        val deletedAt = local.deleted().single().deletedAtEpochMs!!
        runner().resolveSame("local-b", "s-b")
        assertEquals(1, writer.pendingCount())
        runBlocking { writer.flush() }
        val op = sent.last()
        assertEquals("delete", op["type"]!!.jsonPrimitive.content)
        assertEquals("s-b", op["item_id"]!!.jsonPrimitive.content)
        assertEquals(java.time.Instant.ofEpochMilli(deletedAt).toString(), java.time.Instant.parse(op["deleted_at"]!!.jsonPrimitive.content).toString())
    }

    @Test
    fun sameComicOnARowAlreadyDeletedOnTheNodeSendsNothing() {
        seedLookalikes(deleteBatman = true)
        db.applyPage(CollectionChangesResponse(items = listOf(
            ServerCollectionItem(id = "s-b", title = "Batman", issueNumber = "423", publisher = "DC", year = 1988, jobId = "other-2", deletedAt = "2026-10-01T00:00:00+00:00", changeSeq = 9),
        ), cursor = 9))
        runner().resolveSame("local-b", "s-b")
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun separateCopyUploadsItOnceWithItsDeterministicIdAndLeavesTheReviewList() {
        seedLookalikes()
        val item = local.items().single { it.id == "local-h" }
        runner().resolveSeparate("local-h")
        runBlocking { writer.flush() }
        val create = sent.single { it["type"]!!.jsonPrimitive.content == "create" }
        assertEquals(LocalCollectionMigrator.uploadId(item), create["item_id"]!!.jsonPrimitive.content)
        assertEquals("Hulk", create["fields"]!!.jsonObject["title"]!!.jsonPrimitive.content)
        assertEquals(listOf("job-b"), runner().reviewEntries().map { it.local.comicId })
    }

    @Test
    fun separateCopyTwiceDoesNotQueueTwo() {
        seedLookalikes()
        runner().resolveSeparate("local-h")
        runner().resolveSeparate("local-h")
        assertEquals(1, writer.pendingCount())
    }

    @Test
    fun resolvingAnUnknownEntryChangesNothing() {
        seedLookalikes()
        runner().resolveSame("nope", "s-h")
        runner().resolveSeparate("nope")
        assertEquals(2, runner().reviewEntries().size)
        assertEquals(0, writer.pendingCount())
    }

    @Test
    fun theReviewListSurvivesARestartAndEmptiesAsItemsAreResolved() {
        seedLookalikes()
        runner().resolveSame("local-h", "s-h")
        assertEquals(1, LocalCollectionMigrationRunner(local, localFile, db, writer).reviewEntries().size)
        runner().resolveSeparate("local-b")
        assertTrue(runner().reviewEntries().isEmpty())
        assertEquals(0, runner().reviewCount())
    }

    @Test
    fun aCandidateThatNoLongerExistsIsDroppedAndAnEntryWithNoneLeftCanOnlyBeSeparate() {
        seedLookalikes()
        db.applyPage(CollectionChangesResponse(purged = listOf("s-h"), cursor = 10))
        val hulk = runner().reviewEntries().single { it.local.comicId == "job-h" }
        assertTrue(hulk.candidates.isEmpty())
    }

    @Test
    fun theCountMatchesTheEntries() {
        seedLookalikes()
        assertEquals(2, runner().reviewCount())
    }
}
