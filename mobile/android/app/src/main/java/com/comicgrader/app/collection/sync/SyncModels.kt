package com.comicgrader.app.collection.sync

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import retrofit2.http.GET
import retrofit2.http.Query

/**
 * The collection change feed (mobile/wire_contract_v1.md, "Collection change feed"). Lives under /api/collection,
 * a documented exception to the /grading-pipeline surface (mobile/CLAUDE.md, wire_contract_v1.md).
 */
interface CollectionChangesApi {
    @GET("api/collection/changes")
    suspend fun changes(
        @Query("cursor") cursor: Long,
        @Query("limit") limit: Int = PAGE_SIZE,
    ): CollectionChangesResponse

    companion object {
        const val PAGE_SIZE = 500
    }
}

@Serializable
data class CollectionChangesResponse(
    val items: List<ServerCollectionItem> = emptyList(),
    /** Ids removed for good; drop them from the cache. */
    val purged: List<String> = emptyList(),
    val cursor: Long,
    @SerialName("has_more") val hasMore: Boolean = false,
)

/** One collection row as the node serves it. A row with [deletedAt] set is a tombstone (Recently deleted). */
@Serializable
data class ServerCollectionItem(
    val id: String,
    val title: String,
    @SerialName("issue_number") val issueNumber: String? = null,
    val publisher: String? = null,
    val year: Int? = null,
    @SerialName("gcd_issue_id") val gcdIssueId: Int? = null,
    val state: String = "owned",
    val grade: Double? = null,
    @SerialName("grade_source") val gradeSource: String? = null,
    @SerialName("previous_grade") val previousGrade: Double? = null,
    @SerialName("fmv_value") val fmvValue: Double? = null,
    @SerialName("fmv_last_updated") val fmvLastUpdated: String? = null,
    @SerialName("purchase_price") val purchasePrice: Double? = null,
    val notes: String? = null,
    val tags: List<String>? = null,
    @SerialName("state_details") val stateDetails: JsonObject? = null,
    @SerialName("job_id") val jobId: String? = null,
    @SerialName("capture_submission_id") val captureSubmissionId: String? = null,
    /** Filled by the server from the series' primary character (later phase); absent until then. */
    @SerialName("primary_character") val primaryCharacter: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
    @SerialName("deleted_at") val deletedAt: String? = null,
    @SerialName("change_seq") val changeSeq: Long,
)

/** Where the user filed the comic (the node keeps it in state_details). */
val ServerCollectionItem.location: String?
    get() = stateDetails?.get("location")?.takeIf { it !is kotlinx.serialization.json.JsonNull }?.jsonPrimitive?.contentOrNull

/** A cached collection row. */
@Serializable
data class SyncedItem(
    val id: String,
    val title: String,
    val issueNumber: String? = null,
    val publisher: String? = null,
    val year: Int? = null,
    val gcdIssueId: Int? = null,
    val state: String = "owned",
    val grade: Double? = null,
    val gradeSource: String? = null,
    val previousGrade: Double? = null,
    val fmvValue: Double? = null,
    val fmvLastUpdated: String? = null,
    val purchasePrice: Double? = null,
    val notes: String? = null,
    val location: String? = null,
    val tags: List<String> = emptyList(),
    val jobId: String? = null,
    val captureSubmissionId: String? = null,
    val primaryCharacter: String? = null,
    val createdAt: String? = null,
    val updatedAt: String? = null,
    val deletedAt: String? = null,
    val changeSeq: Long,
) {
    val isDeleted: Boolean get() = deletedAt != null

    /** "Title #Issue", the same wording the old local list used. */
    val displayName: String
        get() = if (issueNumber.isNullOrBlank()) title else "$title #$issueNumber"
}

/** How the cached collection is ordered. Unknown values (no price, no grade, no character) always sort last. */
enum class SyncedSort(val label: String) {
    NEWEST("Newest first"),
    OLDEST("Oldest first"),
    GRADE_HIGH("Grade, high to low"),
    GRADE_LOW("Grade, low to high"),
    VALUE_HIGH("Value, high to low"),
    VALUE_LOW("Value, low to high"),
    NAME_AZ("Name, A to Z"),
    NAME_ZA("Name, Z to A"),
    CHARACTER_AZ("Character, A to Z"),
    ;

    companion object {
        val DEFAULT = NEWEST

        fun parse(value: String?): SyncedSort = values().firstOrNull { it.name == value } ?: DEFAULT
    }
}
