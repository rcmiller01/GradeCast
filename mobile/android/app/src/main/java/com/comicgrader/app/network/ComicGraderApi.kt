package com.comicgrader.app.network

import com.comicgrader.app.jobs.PremiumJobStatus
import com.comicgrader.app.upload.PresignRequest
import com.comicgrader.app.upload.PresignResponse
import com.comicgrader.app.upload.ViewUploadStatus
import okhttp3.MultipartBody
import retrofit2.http.Body
import retrofit2.http.Field
import retrofit2.http.FormUrlEncoded
import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.Multipart
import retrofit2.http.POST
import retrofit2.http.Part
import retrofit2.http.Path
import retrofit2.http.PUT

// Served configuration and job polling. The /premium-grading mirror is legacy
// and mobile code must never target it (mobile/CLAUDE.md). The job poll lives
// on /capture-submissions with the rest of the capture archive. The per-view
// upload, grade and presign calls below are kept but not on the production
// path: a tester's photos go through CaptureIntakeApi (mobile/wire_contract_v1.md,
// "Routes the Android app calls").
interface ComicGraderApi {

    @GET("grading-pipeline/slot-plans")
    suspend fun slotPlans(): SlotPlansResponse

    @GET("quality/thresholds")
    suspend fun qualityThresholds(): QualityThresholdsResponse

    @GET("grading-pipeline/guide-strings")
    suspend fun guideStrings(): GuideStringsCatalog

    /**
     * Canonical multipart upload (work order A): one POST per view. Required
     * parts: file, comic_id, view. Optional: slot_plan (first declaration
     * locks), identity fields, quality_acknowledged. The FIRST upload creates
     * the session bound to this caller, so /grading-pipeline/grade sees the
     * views. Returns ViewUploadStatus.
     */
    @Multipart
    @POST("grading-pipeline/upload")
    suspend fun uploadPipelineView(@Part parts: List<MultipartBody.Part>): ViewUploadStatus

    /** Wire contract v1 presign flow: one batch of signed PUT URLs per job. */
    @POST("premium/uploads/presign")
    suspend fun presignUploads(@Body body: PresignRequest): PresignResponse

    /**
     * Wire contract v1 grading jobs: form-urlencoded comic_id, readiness gate
     * first (422 Missing required views), returns PremiumJobStatus. The
     * idempotency key travels as a header and is the durable local record ID.
     */
    @POST("grading-pipeline/grade")
    @FormUrlEncoded
    suspend fun submitGrade(
        @Field("comic_id") comicId: String,
        @Header("Idempotency-Key") idempotencyKey: String,
    ): PremiumJobStatus

    /** Poll job state. Phase labels come from the payload; display verbatim. */
    @GET("capture-submissions/jobs/{job_id}")
    suspend fun jobStatus(@Path("job_id") jobId: String): PremiumJobStatus
}
