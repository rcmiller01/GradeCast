package com.comicgrader.app.collection

import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.io.File
import android.content.Context

/**
 * One collection row as the screens show it: a row of the node's collection synced to this phone
 * ([fromServer], see SyncedItem.toCollectionItem), or a record of the device's own old list, which
 * [CollectionStore] keeps for accounts whose sync is off and which the one-time migration moves to the node.
 */
@Serializable
data class CollectionItem(
    val id: String,
    val comicId: String,
    val gradeStr: String,
    /** Provenance display wording, traveling with the grade. */
    val provenanceDisplay: String,
    val totalDeduction: Double,
    val owned: Boolean = false,
    val acceptedAtEpochMs: Long,
    /** Which comic this is, when the served result carried it. Null for older records. */
    val title: String? = null,
    val issueNumber: String? = null,
    val publisher: String? = null,
    val year: Int? = null,
    /**
     * Set while the comic sits in Recently deleted (30 days). Null for a live comic, so
     * collection files written before this field existed load unchanged.
     */
    val deletedAtEpochMs: Long? = null,
    /** Estimated value in dollars and the date the node last priced it. Served by the node; null when unpriced. */
    val fmvValue: Double? = null,
    val fmvUpdated: String? = null,
    /** The series' primary character, filled by the node; null when unknown. */
    val primaryCharacter: String? = null,
    /** The user's own details (synced collection only): notes, what they paid, where it is kept, tags. */
    val notes: String? = null,
    val purchasePrice: Double? = null,
    val location: String? = null,
    val tags: List<String> = emptyList(),
    /** True for a row that came from the node's collection (the synced cache), not this device's old local list. */
    val fromServer: Boolean = false,
    /** True for a comic on the wantlist: a collection row the account wants rather than has (state "wishlist"). */
    val wanted: Boolean = false,
)

/** Human-readable name: "Title #Issue" when the node served an identity, else the stored comic id. */
val CollectionItem.displayName: String
    get() = when {
        title.isNullOrBlank() -> comicId
        issueNumber.isNullOrBlank() -> title
        else -> "$title #$issueNumber"
    }

/** The comic's identity as served in the result (series, issue, publisher, year). Every part may be absent. */
data class ComicIdentity(
    val title: String? = null,
    val issueNumber: String? = null,
    val publisher: String? = null,
    val year: Int? = null,
)

/**
 * Local, Room-free Collection store for v1: thread-safe in-memory list with
 * optional simple file persistence (JSON array). No grade data is computed or
 * altered here; records are stored exactly as accepted.
 */
class CollectionStore(
    private val backingFile: File? = null,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val json = Json { prettyPrint = false }
    private val items = LinkedHashMap<String, CollectionItem>()

    init {
        backingFile?.let { f ->
            runCatching {
                if (f.exists()) {
                    json.decodeFromString<List<CollectionItem>>(f.readText()).forEach {
                        items[it.id] = it
                    }
                }
            }
        }
    }

    /** Accepts an Audit result as owned by the user and persists it. */
    @Synchronized
    fun accept(
        comicId: String,
        gradeStr: String,
        provenanceDisplay: String,
        totalDeduction: Double,
        id: String = "coll-${clock()}-$comicId",
        identity: ComicIdentity? = null,
    ): CollectionItem {
        val item = CollectionItem(
            id = id,
            comicId = comicId,
            gradeStr = gradeStr,
            provenanceDisplay = provenanceDisplay,
            totalDeduction = round2(totalDeduction),
            owned = true,
            acceptedAtEpochMs = clock(),
            title = identity?.title?.takeIf { it.isNotBlank() },
            issueNumber = identity?.issueNumber?.takeIf { it.isNotBlank() },
            publisher = identity?.publisher?.takeIf { it.isNotBlank() },
            year = identity?.year,
        )
        items[item.id] = item
        persist()
        return item
    }

    /** Live comics only. Comics in Recently deleted are not part of the collection. */
    @Synchronized
    fun items(): List<CollectionItem> = items.values.filter { it.deletedAtEpochMs == null }

    /** Number of live comics. */
    @Synchronized
    fun count(): Int = items().size

    /** Comics in Recently deleted, soonest to expire first. */
    @Synchronized
    fun deleted(): List<CollectionItem> =
        items.values.filter { it.deletedAtEpochMs != null }.sortedBy { it.deletedAtEpochMs }

    /** Moves live comics into Recently deleted. Returns the ids that changed. */
    @Synchronized
    fun delete(ids: Collection<String>): List<String> {
        val stamp = clock()
        val changed = ids.filter { id -> items[id]?.let { it.deletedAtEpochMs == null } == true }
        changed.forEach { id -> items[id] = items.getValue(id).copy(deletedAtEpochMs = stamp) }
        if (changed.isNotEmpty()) persist()
        return changed
    }

    /** Brings comics back with all their data. Returns the ids that were restored. */
    @Synchronized
    fun restore(ids: Collection<String>): List<String> {
        val changed = ids.filter { id -> items[id]?.deletedAtEpochMs != null }
        changed.forEach { id -> items[id] = items.getValue(id).copy(deletedAtEpochMs = null) }
        if (changed.isNotEmpty()) persist()
        return changed
    }

    /** Delete forever. Only comics already in Recently deleted can be erased. Returns how many. */
    @Synchronized
    fun purge(ids: Collection<String>): Int {
        val gone = ids.filter { id -> items[id]?.deletedAtEpochMs != null }
        gone.forEach { items.remove(it) }
        if (gone.isNotEmpty()) persist()
        return gone.size
    }

    /** Empty Recently deleted. Returns how many comics were erased. */
    @Synchronized
    fun empty(): Int = purge(deleted().map { it.id })

    /** Removes comics whose 30 days are up. Never removes one early. Returns how many. */
    @Synchronized
    fun sweepExpired(now: Long = clock()): Int {
        val expired = items.values
            .filter { it.deletedAtEpochMs != null && RecentlyDeletedRules.expiresAt(it.deletedAtEpochMs) <= now }
            .map { it.id }
        expired.forEach { items.remove(it) }
        if (expired.isNotEmpty()) persist()
        return expired.size
    }

    private fun persist() {
        val f = backingFile ?: return
        runCatching {
            f.parentFile?.mkdirs()
            f.writeText(json.encodeToString(items.values.toList()))
        }
    }

    companion object {
        /**
         * WO-D finding 7: the single application-scoped, file-backed store.
         * Created once at activity level and passed down to every UI site;
         * never constructed ad hoc at a UI boundary.
         */
        fun fromContext(context: Context): CollectionStore =
            CollectionStore(backingFile = File(context.filesDir, "collection.json"))
                .also { it.sweepExpired() } // drop comics whose 30 days ran out while the app was closed
    }
}

internal fun round2(v: Double): Double = Math.round(v * 100) / 100.0
