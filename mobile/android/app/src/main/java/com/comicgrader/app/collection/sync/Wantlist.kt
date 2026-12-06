package com.comicgrader.app.collection.sync

import com.comicgrader.app.collection.CollectionItem
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import retrofit2.HttpException
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Query

/**
 * The wantlist's one route of its own (alpha plan M2.5): puts a comic on the caller's wantlist, and the same issue
 * added again, from this phone or another device, is the same entry. Not the `/wantlist/...` routes, which are an
 * older operator-only deal-alert feature. See mobile/wire_contract_v1.md.
 */
interface WantlistApi {
    @POST("api/collection/wantlist")
    suspend fun add(@Body comic: WantedComicIn): WantedComicAdded

    /** The comics catalogue (GCD), as the web's wantlist and its "what comic is this" search use it. */
    @GET("account-settings/gcd-search")
    suspend fun search(@Query("query") query: String, @Query("issue_number") issueNumber: String? = null): CatalogResults
}

@Serializable
data class CatalogResults(val results: List<CatalogIssue> = emptyList())

/** One issue in the catalogue. [year] is the year the series began; [publicationDate] is when this issue came out. */
@Serializable
data class CatalogIssue(
    @SerialName("gcd_id") val gcdId: String,
    val title: String,
    @SerialName("issue_number") val issueNumber: String = "",
    val publisher: String = "",
    val year: Int? = null,
    @SerialName("publication_date") val publicationDate: String? = null,
    val variant: String? = null,
)

sealed interface CatalogSearch {
    data class Found(val issues: List<CatalogIssue>) : CatalogSearch

    /** One sentence for the screen. */
    data class Failed(val message: String) : CatalogSearch
}

/** The body the node takes. Text fields it treats as optional are empty strings, never null. */
@Serializable
data class WantedComicIn(
    val title: String,
    @SerialName("issue_number") val issueNumber: String = "",
    val publisher: String = "",
    val year: Int? = null,
    val notes: String? = null,
    val variant: String? = null,
    /** The catalogue's id for the issue, when it was picked from a search: the server then knows exactly which issue. */
    @SerialName("gcd_issue_id") val gcdIssueId: Int? = null,
)

@Serializable
data class WantedComicAdded(
    val item: WantedRow,
    /** False when the same issue was already on the wantlist: the answer is that entry, unchanged. */
    val created: Boolean = true,
)

/** The added row as the node answers it (the collection's own row, without a feed position). */
@Serializable
data class WantedRow(
    val id: String,
    val title: String,
    @SerialName("issue_number") val issueNumber: String? = null,
    val publisher: String? = null,
    val year: Int? = null,
    @SerialName("gcd_issue_id") val gcdIssueId: Int? = null,
    val state: String = WISHLIST_STATE,
    val notes: String? = null,
    val tags: List<String>? = null,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
)

/** What the person typed in the add form, or picked from the catalogue. Blank optional fields are left out. */
data class WantedComicInput(
    val title: String,
    val issueNumber: String = "",
    val publisher: String = "",
    val year: Int? = null,
    val notes: String = "",
    val variant: String = "",
    val gcdIssueId: Int? = null,
)

sealed interface WantlistAddResult {
    /** One sentence for the screen. */
    val message: String

    data class Added(val itemId: String, override val message: String, val alreadyThere: Boolean) : WantlistAddResult

    data class NotAdded(override val message: String) : WantlistAddResult
}

/** The node's limits on a wanted comic (impressable-node/app/api/collection.py, WantedComic). */
object WantedComicLimits {
    const val TITLE = 300
    const val ISSUE = 30
    const val PUBLISHER = 200
    const val NOTES = 10_000
    const val VARIANT = 200
    val YEARS = 1800..2100
}

/**
 * The phone's wantlist (alpha plan M4.5, gap G5; Robert, 14 Oct: add, save and sync). A wanted comic is a row of the
 * account's own collection in the state "wishlist" (plan decision 2.5), so it is read from the synced cache like any
 * comic, removed into Recently deleted through the ops queue (works offline, 30 days to restore), and moved into the
 * collection with an ordinary edit.
 *
 * Adding goes through POST api/collection/wantlist and needs a connection; it is never queued. That route is where the
 * node keeps one entry per issue, even when two devices add the same comic at once, and it is what the web uses, whose
 * add also needs a connection (plan 2.5, kept by Robert on 12 Nov). The queue's `create` op is the one-time move of a
 * phone's old local collection: it has no such check, and marks the row as moved from a phone.
 */
private const val BY_HAND = "You can still add a comic by hand."

class WantlistRepository(
    private val db: SyncedCollectionDb,
    private val writer: CollectionWriter,
    private val api: WantlistApi,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    /** The wanted comics in the synced cache, newest first. */
    fun wanted(): List<CollectionItem> = db.wanted().map { it.toCollectionItem() }

    /**
     * Searches the catalogue as the web does: "Title #issue" is read as a title and an issue. A catalogue out of
     * reach says so; the comic can still be added by hand.
     */
    suspend fun search(text: String): CatalogSearch {
        val typed = text.trim()
        if (typed.length < 2) return CatalogSearch.Failed("Type at least two letters to search.")
        val match = Regex("""^(.*?)\s+#([^#]+)$""").find(typed)
        val query = match?.groupValues?.get(1)?.trim() ?: typed
        val issue = match?.groupValues?.get(2)?.trim()
        return try {
            CatalogSearch.Found(api.search(query, issue).results)
        } catch (e: CancellationException) {
            throw e
        } catch (e: HttpException) {
            val said = runCatching {
                val raw = e.response()?.errorBody()?.string().orEmpty()
                (com.comicgrader.app.network.comicGraderJson.parseToJsonElement(raw) as kotlinx.serialization.json.JsonObject)["detail"]
                    .let { it as? kotlinx.serialization.json.JsonPrimitive }?.takeIf { it.isString }?.content
            }.getOrNull()
            CatalogSearch.Failed("${said ?: "The catalogue search is unavailable."} $BY_HAND")
        } catch (_: IOException) {
            CatalogSearch.Failed("The catalogue could not be reached. Check your connection. $BY_HAND")
        } catch (_: Exception) {
            CatalogSearch.Failed("The catalogue's answer could not be read. $BY_HAND")
        }
    }

    suspend fun add(input: WantedComicInput): WantlistAddResult {
        val title = input.title.tidy()
        if (title.isEmpty()) return WantlistAddResult.NotAdded("A wanted comic needs a title.")
        if (input.year != null && input.year !in WantedComicLimits.YEARS) {
            return WantlistAddResult.NotAdded("The year must be between ${WantedComicLimits.YEARS.first} and ${WantedComicLimits.YEARS.last}.")
        }
        val body = WantedComicIn(
            title = title.take(WantedComicLimits.TITLE),
            issueNumber = input.issueNumber.tidy().take(WantedComicLimits.ISSUE),
            publisher = input.publisher.tidy().take(WantedComicLimits.PUBLISHER),
            year = input.year,
            notes = input.notes.trim().takeIf { it.isNotEmpty() }?.take(WantedComicLimits.NOTES),
            variant = input.variant.tidy().takeIf { it.isNotEmpty() }?.take(WantedComicLimits.VARIANT),
            gcdIssueId = input.gcdIssueId?.takeIf { it > 0 },
        )
        val answer = try {
            api.add(body)
        } catch (e: CancellationException) {
            throw e
        } catch (e: HttpException) {
            return WantlistAddResult.NotAdded(
                when (e.code()) {
                    401, 403 -> "Not added. Sign in again, then try again."
                    422 -> "Not added. Check the title, issue and year."
                    else -> "Not added. The server could not save it (HTTP ${e.code()}). Try again."
                },
            )
        } catch (_: IOException) {
            return WantlistAddResult.NotAdded("Not added. Check your connection and try again.")
        } catch (_: Exception) {
            return WantlistAddResult.NotAdded("The server's answer could not be read. If the comic was added, it shows after the next sync.")
        }
        val row = answer.item
        val cached = db.get(row.id)
        when {
            // Shown at once; the change feed's copy (a real feed position) replaces it at the next sync.
            cached == null -> db.replaceFromServer(row.toServerItem())
            // Removed on this phone a moment ago and the removal has not reached the node: wanting it again undoes it.
            cached.isDeleted -> writer.restore(listOf(row.id))
        }
        val name = if (row.issueNumber.isNullOrBlank()) row.title else "${row.title} #${row.issueNumber}"
        return if (answer.created) {
            WantlistAddResult.Added(row.id, "Added $name to your wantlist", alreadyThere = false)
        } else {
            WantlistAddResult.Added(row.id, "$name is already on your wantlist", alreadyThere = true)
        }
    }

    /** Into Recently deleted for 30 days, queued so it works offline. */
    fun remove(id: String) = writer.delete(listOf(id))

    /** Undo for the 10 seconds after [remove]. */
    fun undoRemove(id: String) = writer.restore(listOf(id))

    /** "I have it now": the comic moves from the wantlist into the collection. False when nothing was queued. */
    fun haveIt(id: String): Boolean = writer.edit(id, EditFields(state = "owned"))

    private fun String.tidy(): String = trim().split(Regex("\\s+")).filter { it.isNotEmpty() }.joinToString(" ")

    private fun WantedRow.toServerItem() = ServerCollectionItem(
        id = id, title = title, issueNumber = issueNumber, publisher = publisher, year = year, gcdIssueId = gcdIssueId,
        state = state, notes = notes, tags = tags,
        createdAt = createdAt?.takeIf { parsesAsOffsetTime(it) } ?: java.time.Instant.ofEpochMilli(clock()).toString(),
        updatedAt = updatedAt,
        // No feed position yet: any row the feed delivers for this id replaces this one.
        changeSeq = 0,
    )

    private fun parsesAsOffsetTime(value: String): Boolean =
        runCatching { java.time.OffsetDateTime.parse(value) }.isSuccess

    companion object {
        /**
         * A catalogue issue as a comic to want, as the web does it (impressable-pwa/src/utils/wantedComic.ts): the
         * catalogue's year is the year the series began, so the issue's year is read from its publication date and
         * left out when that is not known.
         */
        fun inputFor(issue: CatalogIssue): WantedComicInput = WantedComicInput(
            title = issue.title,
            issueNumber = issue.issueNumber,
            publisher = issue.publisher,
            year = Regex("""\b(1[89]\d\d|20\d\d)\b""").find(issue.publicationDate.orEmpty())?.groupValues?.get(1)?.toInt(),
            variant = issue.variant.orEmpty(),
            gcdIssueId = issue.gcdId.toIntOrNull()?.takeIf { it > 0 },
        )
    }
}
