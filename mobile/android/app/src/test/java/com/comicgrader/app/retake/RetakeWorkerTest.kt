package com.comicgrader.app.retake

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.work.ListenableWorker
import androidx.work.testing.TestListenableWorkerBuilder
import androidx.work.workDataOf
import com.comicgrader.app.jobs.CaptureFileEvidence
import com.comicgrader.app.network.CaptureIntakeApi
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import com.comicgrader.app.network.comicGraderJson
import com.comicgrader.app.upload.CaptureCompleteWire
import java.io.File
import kotlin.io.path.createTempDirectory
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.encodeToString
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class RetakeWorkerTest {
    private val context: Context = ApplicationProvider.getApplicationContext()

    @Test fun `worker uploads only selected replacement then completes`() = runTest {
        val server = MockWebServer().apply { start() }
        try {
            val store = fixtureStore()
            val record = fixtureRecord(store)
            store.save(record)
            server.enqueue(MockResponse().setBody(comicGraderJson.encodeToString(record.plan)))
            val replacement = record.assets.getValue("front_flat")
            server.enqueue(MockResponse().setBody("""{"submission_id":"submission-1","asset_id":"new","client_asset_id":"${stableId(record.plan.planId, "front_flat", replacement.sha256)}","slot":"front_flat","revision":2,"byte_size":${replacement.byteSize},"sha256":"${replacement.sha256}","archived_at":"now"}"""))
            server.enqueue(MockResponse().setBody(comicGraderJson.encodeToString(CaptureCompleteWire("submission-1", "completed", "child-1", "manifest"))))
            val result = worker(store, server).doWork()
            assert(result is ListenableWorker.Result.Success)
            assertEquals("/capture-submissions/submission-1/retake-plan?job_id=job-1", server.takeRequest().path)
            assertEquals("/capture-submissions/submission-1/slots/front_flat", server.takeRequest().path)
            assertEquals("/capture-submissions/submission-1/retake-plan:complete", server.takeRequest().path)
            assertEquals(3, server.requestCount)
        } finally { server.shutdown() }
    }

    @Test fun `completed plan replay returns child without uploading`() = runTest {
        val server = MockWebServer().apply { start() }
        try {
            val store = fixtureStore(); val record = fixtureRecord(store); store.save(record)
            server.enqueue(MockResponse().setBody(comicGraderJson.encodeToString(record.plan.copy(status="completed", childJobId="child-existing"))))
            val result = worker(store, server).doWork()
            assert(result is ListenableWorker.Result.Success)
            assertEquals(1, server.requestCount)
            assertEquals("child-existing", store.load("plan-1")?.completionJobId)
        } finally { server.shutdown() }
    }

    private fun worker(store: RetakePlanStore, server: MockWebServer): RetakeWorker =
        TestListenableWorkerBuilder<RetakeWorker>(context).setInputData(workDataOf(RetakeWorker.KEY_PLAN_ID to "plan-1"))
            .setWorkerFactory(object : androidx.work.WorkerFactory() {
                override fun createWorker(appContext: Context, workerClassName: String, workerParameters: androidx.work.WorkerParameters) =
                    RetakeWorker(appContext, workerParameters,
                        apiFactory = { NetworkModule.retrofit(server.url("/").toString(), OkHttpClient()).create(CaptureIntakeApi::class.java) },
                        storeFactory = { store })
            }).build()

    private fun fixtureStore() = RetakePlanStore.fromDirectory(createTempDirectory("retake-worker").toFile(), "owner")
    private fun fixtureRecord(store: RetakePlanStore): RetakePlanStore.Record {
        val plan = capturePlan(); val dir = store.captureDir("plan-1")
        fun asset(slot: String, replacement: Boolean, bytes: ByteArray): RetakePlanStore.LocalAsset {
            val file = File(dir, "$slot.jpg").apply { writeBytes(bytes) }; val evidence = CaptureFileEvidence.forPath(file.path)
            return RetakePlanStore.LocalAsset(slot, file.path, requireNotNull(evidence.sha256), requireNotNull(evidence.sizeBytes), replacement)
        }
        val wire = RetakePlanWire("plan-1", "hash", "started", "submission-1", "job-1", "five", RetakeSlotPlanWire.from(plan), "policy", emptyList(), listOf("front_flat"), emptyList(), listOf("front_flat"), listOf("back_flat"), emptyList())
        return RetakePlanStore.Record(wire, "owner", plan, mapOf("front_flat" to asset("front_flat", true, byteArrayOf(1)), "back_flat" to asset("back_flat", false, byteArrayOf(2))), setOf("front_flat"))
    }
    private fun capturePlan() = SlotPlan("five", 1, false, true, slots=listOf(
        SlotPlanSlot("front_flat", "flat", 1, true, true, guide=SlotGuide(title="Front", body="front")),
        SlotPlanSlot("back_flat", "flat", 2, true, true, guide=SlotGuide(title="Back", body="back"))))
    private fun stableId(plan: String, slot: String, sha: String) = java.util.UUID.nameUUIDFromBytes("$plan:$slot:$sha".encodeToByteArray()).toString()
}
