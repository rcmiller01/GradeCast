package com.comicgrader.app.retake

import android.content.Context
import androidx.work.CoroutineWorker
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import com.comicgrader.app.BuildConfig
import com.comicgrader.app.auth.AppIdentity
import com.comicgrader.app.network.CaptureIntakeApi
import com.comicgrader.app.network.NetworkModule
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.asRequestBody
import retrofit2.HttpException
import java.io.File
import java.util.UUID

class RetakeWorker(
    context: Context,
    params: WorkerParameters,
    private val apiFactory: (Context) -> CaptureIntakeApi = ::productionApi,
    private val storeFactory: (Context) -> RetakePlanStore = RetakePlanStore::fromContext,
) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val planId = inputData.getString(KEY_PLAN_ID) ?: return Result.failure()
        val store = storeFactory(applicationContext)
        val record = try { requireNotNull(store.load(planId)) } catch (_: Exception) { return Result.failure() }
        record.completionJobId?.let { return Result.success(workDataOf(KEY_CHILD_JOB_ID to it)) }
        if (!record.acceptedReplacementSlots.containsAll(record.plan.selectedSlots)) return Result.failure()
        val api = apiFactory(applicationContext)
        return try {
            val fresh = api.retakePlan(record.plan.submissionId, record.plan.sourceJobId)
            require(fresh.planId == record.plan.planId)
            if (fresh.childJobId != null || fresh.status == "completed") {
                val child = fresh.childJobId ?: return Result.failure()
                store.save(record.copy(plan = fresh, completionJobId = child))
                return Result.success(workDataOf(KEY_CHILD_JOB_ID to child))
            }
            require(fresh.status == "started" && fresh.planHash == record.plan.planHash)
            val replacementAcknowledgments = mutableMapOf<String, com.comicgrader.app.jobs.WarningAcknowledgment>()
            for (slot in record.plan.selectedSlots) {
                val asset = requireNotNull(record.assets[slot])
                val file = File(asset.path)
                val clientAssetId = UUID.nameUUIDFromBytes("${record.plan.planId}:$slot:${asset.sha256}".encodeToByteArray()).toString()
                val receipt = api.uploadCaptureSlot(record.plan.submissionId, slot, listOf(
                    MultipartBody.Part.createFormData("client_asset_id", clientAssetId),
                    MultipartBody.Part.createFormData("retake_plan_id", record.plan.planId),
                    MultipartBody.Part.createFormData("file", file.name, file.asRequestBody("image/jpeg".toMediaType())),
                    MultipartBody.Part.createFormData("metadata_json", "{\"app_sha256\":\"${asset.sha256}\"}"),
                ))
                require(receipt.clientAssetId == clientAssetId && receipt.slot == slot && receipt.sha256 == asset.sha256 && receipt.byteSize == asset.byteSize)
                record.replacementWarningPolicies[slot]?.let { policy ->
                    replacementAcknowledgments[slot] = com.comicgrader.app.jobs.WarningAcknowledgment(receipt.sha256, policy)
                }
            }
            val completed = api.completeRetake(record.plan.submissionId, CompleteRetakeWire(record.plan.planId, record.plan.planHash, record.acknowledgedWarnings + replacementAcknowledgments))
            store.save(record.copy(completionJobId = completed.jobId))
            Result.success(workDataOf(KEY_CHILD_JOB_ID to completed.jobId))
        } catch (e: HttpException) {
            if (e.code() == 408 || e.code() == 429 || e.code() >= 500) Result.retry() else Result.failure()
        } catch (_: java.io.IOException) { Result.retry() }
        catch (_: Exception) { Result.failure() }
    }

    companion object {
        const val KEY_PLAN_ID = "retake_plan_id"
        const val KEY_CHILD_JOB_ID = "child_job_id"
        fun uniqueName(planId: String) = "capture-retake-$planId"
        private fun productionApi(context: Context): CaptureIntakeApi {
            val client = NetworkModule.uploadHttp(AppIdentity.provider(context), AppIdentity.authenticator(context, BuildConfig.SERVER_BASE_URL))
            return NetworkModule.retrofit(BuildConfig.SERVER_BASE_URL, client).create(CaptureIntakeApi::class.java)
        }
    }
}
