package com.comicgrader.app.collection.sync

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import retrofit2.http.Body
import retrofit2.http.POST

/** Write operations (docs/PLAN_20261009_one_collection_android_sync.md, phase 3). See wire_contract_v1.md. */
interface CollectionOpsApi {
    @POST("api/collection/ops")
    suspend fun ops(@Body body: OpsRequest): OpsResponse

    companion object {
        const val MAX_OPS = 100
    }
}

@Serializable
data class OpsRequest(val ops: List<OpIn>)

@Serializable
data class OpIn(
    @SerialName("op_id") val opId: String,
    val type: String,
    @SerialName("item_id") val itemId: String? = null,
    val ids: List<String>? = null,
    val fields: JsonObject? = null,
    @SerialName("edited_at") val editedAt: String? = null,
    /** delete only: when the user deleted it (kept so the 30 days do not restart). */
    @SerialName("deleted_at") val deletedAt: String? = null,
)

@Serializable
data class OpsResponse(val results: List<OpResult> = emptyList())

@Serializable
data class OpResult(
    @SerialName("op_id") val opId: String,
    /** applied, duplicate, not_found or rejected. */
    val status: String,
    val item: ServerCollectionItem? = null,
    val reason: String? = null,
    @SerialName("ignored_fields") val ignoredFields: List<String>? = null,
    val purged: List<String>? = null,
    @SerialName("possible_duplicate") val possibleDuplicate: Boolean? = null,
)

/**
 * The user's own fields a phone can change. A null field is "not touched"; for [notes] and [location] an empty
 * string clears the value.
 */
data class EditFields(
    val notes: String? = null,
    val purchasePrice: Double? = null,
    val location: String? = null,
    val tags: List<String>? = null,
    val state: String? = null,
)

/** A comic saved on the phone before sync existed, as the node's `create` op takes it. */
data class CreateFields(
    val title: String,
    val issueNumber: String? = null,
    val publisher: String? = null,
    val year: Int? = null,
    val state: String = "owned",
    val grade: Double? = null,
    /** ai_fuzzy, ai_full, ai_premium, manual or certified; required when [grade] is set. */
    val gradeSource: String? = null,
    val comicId: String? = null,
    val createdAtEpochMs: Long? = null,
    val deletedAtEpochMs: Long? = null,
)

/** A change made on the phone that the node has not confirmed yet. */
data class PendingOp(
    val seq: Long,
    val opId: String,
    val type: String,
    val itemId: String?,
    val ids: List<String>,
    val fields: JsonObject?,
    /** When the user made the change; this, not the send time, decides "newest edit wins". */
    val editedAt: String,
    /** What the cache looked like before the change, so a refused change can be undone. */
    val before: kotlinx.serialization.json.JsonElement?,
    val attempts: Int,
    val createdAtEpochMs: Long,
)

/** Something the user should be told about a change that did not go through as they made it. */
data class WriteNotice(val itemId: String?, val message: String)

sealed class FlushResult {
    data class Done(val sent: Int, val notices: List<WriteNotice>) : FlushResult()
    data class Failed(val reason: SyncFailure, val message: String? = null) : FlushResult()
}
