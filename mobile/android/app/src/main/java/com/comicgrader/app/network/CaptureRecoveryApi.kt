package com.comicgrader.app.network

import com.comicgrader.app.jobs.CaptureRetryRequest
import com.comicgrader.app.upload.CaptureCompleteWire
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path

@Serializable
data class LatestCaptureJob(@SerialName("job_id") val jobId: String? = null)

interface CaptureRecoveryApi {
    @GET("capture-submissions/latest-job")
    suspend fun latestJob(): LatestCaptureJob

    @POST("capture-submissions/jobs/{job_id}/retry")
    suspend fun retryJob(
        @Path("job_id") jobId: String,
        @Body request: CaptureRetryRequest,
    ): CaptureCompleteWire
}
