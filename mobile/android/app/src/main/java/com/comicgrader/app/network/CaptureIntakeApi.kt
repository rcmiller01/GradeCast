package com.comicgrader.app.network

import com.comicgrader.app.upload.CaptureArchiveReceiptWire
import com.comicgrader.app.upload.CaptureCompleteWire
import com.comicgrader.app.upload.CaptureSubmissionCreateWire
import com.comicgrader.app.upload.CaptureSubmissionWire
import com.comicgrader.app.upload.CaptureTelemetryBatchWire
import com.comicgrader.app.upload.CaptureTelemetryReceiptWire
import okhttp3.MultipartBody
import retrofit2.http.Body
import retrofit2.http.Multipart
import retrofit2.http.POST
import retrofit2.http.Part
import retrofit2.http.Path
import retrofit2.http.PUT
import retrofit2.http.GET
import retrofit2.http.Query
import okhttp3.ResponseBody
import com.comicgrader.app.retake.*

/** Isolated mobile archive surface so existing grading API test fakes stay strict. */
interface CaptureIntakeApi {
    @GET("capture-submissions/retake-plans/pending")
    suspend fun pendingRetakePlans(): PendingRetakePlansWire

    @GET("capture-submissions/{submission_id}/retake-plan")
    suspend fun retakePlan(@Path("submission_id") submissionId: String, @Query("job_id") sourceJobId: String): RetakePlanWire

    @POST("capture-submissions/{submission_id}/retake-plan:begin")
    suspend fun beginRetake(@Path("submission_id") submissionId: String, @Body body: BeginRetakeWire): RetakePlanWire

    @GET("capture-submissions/{submission_id}/assets/{asset_id}")
    suspend fun captureAsset(@Path("submission_id") submissionId: String, @Path("asset_id") assetId: String): ResponseBody

    @Multipart
    @POST("capture-submissions/quality-check")
    suspend fun checkRetakeQuality(@Part parts: List<MultipartBody.Part>): RetakeQualityWire

    @POST("capture-submissions/{submission_id}/retake-plan:complete")
    suspend fun completeRetake(@Path("submission_id") submissionId: String, @Body body: CompleteRetakeWire): CaptureCompleteWire
    @POST("capture-submissions")
    suspend fun createCaptureSubmission(
        @Body body: CaptureSubmissionCreateWire,
    ): CaptureSubmissionWire

    @Multipart
    @PUT("capture-submissions/{submission_id}/slots/{slot}")
    suspend fun uploadCaptureSlot(
        @Path("submission_id") submissionId: String,
        @Path("slot") slot: String,
        @Part parts: List<MultipartBody.Part>,
    ): CaptureArchiveReceiptWire

    @POST("capture-submissions/{submission_id}/events:batch")
    suspend fun appendCaptureEvents(
        @Path("submission_id") submissionId: String,
        @Body body: CaptureTelemetryBatchWire,
    ): CaptureTelemetryReceiptWire

    @POST("capture-submissions/{submission_id}/complete")
    suspend fun completeCaptureSubmission(
        @Path("submission_id") submissionId: String,
    ): CaptureCompleteWire
}
