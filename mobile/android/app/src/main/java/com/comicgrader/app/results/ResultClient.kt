package com.comicgrader.app.results

import com.comicgrader.app.network.comicGraderJson
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

/**
 * A comic's result and the account's past comics, from the routes the web uses (alpha plan M4.2, gaps G2,
 * G12 and G15; `impressable-node/app/services/capture_result.py` and `capture_audit_queue.py`).
 *
 * The server decides where a comic is. A grade exists only once its owner's audit is complete and locked;
 * before that nothing on the phone shows one (decisions 14 and 16, Robert, 12 and 13 Nov). The audit
 * itself is done on the web.
 */
interface ResultApi {
    @GET("capture-submissions/audit-queue")
    suspend fun history(
        @Query("state") state: String = "all",
        @Query("order") order: String = "newest",
        @Query("limit") limit: Int = HISTORY_PAGE,
        @Query("cursor") cursor: String? = null,
    ): HistoryPage

    @GET("capture-submissions/{submission_id}/result")
    suspend fun result(@Path("submission_id") submissionId: String): CaptureResult

    @POST("capture-submissions/{submission_id}/result")
    suspend fun lock(@Path("submission_id") submissionId: String): CaptureResult

    companion object {
        const val HISTORY_PAGE = 30
    }
}

class ResultClient(baseUrl: String, client: OkHttpClient) {
    private val api = Retrofit.Builder()
        .baseUrl(baseUrl)
        .client(client)
        .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType()))
        .build()
        .create(ResultApi::class.java)

    /** Every comic of the account, newest first; pass the last page's [HistoryPage.nextCursor] for older ones. */
    suspend fun history(cursor: String? = null): HistoryPage = withContext(Dispatchers.IO) { api.history(cursor = cursor) }

    /**
     * Where the comic is. A completed audit is locked into its grade here, once, as the web does when the
     * result is opened; the server makes a second ask harmless.
     */
    suspend fun resultFor(submissionId: String): CaptureResult = withContext(Dispatchers.IO) {
        val read = api.result(submissionId)
        if (read.state == ResultState.NEEDS_LOCK) api.lock(submissionId) else read
    }

    companion object {
        /** The server's own words for a refusal, or [fallback]. */
        fun words(error: Throwable, fallback: String): String {
            if (error is com.comicgrader.app.auth.AuthenticationRequiredException) return "Your sign-in has ended. Sign in again."
            val raw = (error as? HttpException)?.response()?.errorBody()?.string() ?: return fallback
            val detail = runCatching {
                comicGraderJson.parseToJsonElement(raw).let { it as? kotlinx.serialization.json.JsonObject }?.get("detail")
            }.getOrNull()
            return (detail as? kotlinx.serialization.json.JsonPrimitive)?.takeIf { it.isString }?.content ?: fallback
        }
    }
}

enum class ResultState {
    UPLOADING, PROCESSING, FAILED, NEEDS_AUDIT, NEEDS_LOCK, READY, UNKNOWN;

    companion object {
        fun of(code: String): ResultState = entries.firstOrNull { it.name.equals(code, ignoreCase = true) } ?: UNKNOWN
    }
}

@Serializable
data class ResultFailure(val code: String? = null, val message: String = "", val retryable: Boolean = false)

@Serializable
data class ResultCounts(
    val kept: Int = 0,
    val rejected: Int = 0,
    val added: Int = 0,
    @SerialName("severity_changed") val severityChanged: Int = 0,
    @SerialName("type_changed") val typeChanged: Int = 0,
    val noted: Int = 0,
)

/** One line of the audited defect list, as the server words it. */
@Serializable
data class ResultDefect(
    val id: String,
    val view: String,
    val type: String = "",
    val label: String,
    val status: String,
    val severity: String? = null,
    @SerialName("ai_severity") val aiSeverity: String? = null,
    @SerialName("ai_type") val aiType: String? = null,
    @SerialName("rejected_because") val rejectedBecause: String? = null,
    val note: String? = null,
    val count: Int? = null,
    val state: String? = null,
)

/** What comic it is and who says so (alpha plan M2.7): "you", "cover" or "none". */
@Serializable
data class ResultIdentity(val name: String = "", val source: String = "none")

@Serializable
data class ModelUse(
    val model: String,
    val providers: List<String> = emptyList(),
    val calls: Int = 0,
    @SerialName("cost_usd") val costUsd: Double? = null,
)

/** The model calls made for a comic and, on its owner's own key only, what they cost (alpha plan M2.10). */
@Serializable
data class ModelCost(
    @SerialName("paid_by") val paidBy: String = "gradecast",
    @SerialName("cost_usd") val costUsd: Double? = null,
    @SerialName("cost_complete") val costComplete: Boolean? = null,
    val calls: Int = 0,
    val models: List<ModelUse> = emptyList(),
)

/** GET /capture-submissions/{id}/result. [grade] is present only in [ResultState.READY]: the locked grade. */
@Serializable
data class CaptureResult(
    @SerialName("submission_id") val submissionId: String,
    @SerialName("job_id") val jobId: String? = null,
    @SerialName("state") val stateCode: String,
    val title: String? = null,
    val grade: String? = null,
    @SerialName("locked_at") val lockedAt: String? = null,
    val counts: ResultCounts? = null,
    val defects: List<ResultDefect> = emptyList(),
    @SerialName("check_by_eye") val checkByEye: List<String> = emptyList(),
    @SerialName("not_checked") val notChecked: List<String> = emptyList(),
    val disclaimer: String? = null,
    val reviewed: Int? = null,
    val total: Int? = null,
    val failure: ResultFailure? = null,
    @SerialName("email_when_ready") val emailWhenReady: Boolean = false,
    val identity: ResultIdentity? = null,
    val cost: ModelCost? = null,
) {
    val state: ResultState get() = ResultState.of(stateCode)

    /** A comic whose grading stopped on its owner's model key is paused, not failed: fix the key and resume. */
    val paused: Boolean get() = failure?.code?.startsWith("own_key_") == true

    /** The owner's name for it, else the cover's reading, else the audit's title. */
    val name: String? get() = identity?.name?.takeIf { it.isNotBlank() } ?: title?.takeIf { it.isNotBlank() }
}

/** One comic in History. [grade] is the locked grade, only once the audit is complete and locked. */
@Serializable
data class HistoryItem(
    @SerialName("submission_id") val submissionId: String,
    @SerialName("job_id") val jobId: String? = null,
    @SerialName("state") val stateCode: String,
    val title: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
    val grade: String? = null,
    val reviewed: Int = 0,
    val total: Int = 0,
    val failure: ResultFailure? = null,
)

@Serializable
data class HistoryPage(
    val items: List<HistoryItem> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
)
