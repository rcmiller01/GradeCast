package com.comicgrader.app.collection.sync

import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import com.comicgrader.app.collection.naturalCompare
import com.comicgrader.app.network.comicGraderJson
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * The phone's cache of the server collection, plus the outbox of changes the node has not confirmed yet.
 * The server is the source of truth; this holds what the change feed last delivered and the feed cursor, so the
 * screens read it offline and sort it by any column. A page and its cursor are applied in one transaction, so a
 * failure never leaves the cursor ahead of the rows. A change made on the phone is applied here at once and
 * queued in the outbox in the same transaction; a pulled row never undoes a change that is still waiting.
 *
 * Plain SQLite on purpose: Room needs KSP and its compiler, which this build does not have, and
 * a few thousand to 20,000 flat rows do not need more (plan section 3.4, decision recorded there).
 *
 * [name] null keeps the database in memory (tests).
 */
class SyncedCollectionDb(context: Context, name: String? = "collection_cache.db") :
    SQLiteOpenHelper(context, name, null, VERSION) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """CREATE TABLE collection_item (
                id TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL, issue_number TEXT, publisher TEXT, year INTEGER,
                gcd_issue_id INTEGER, state TEXT NOT NULL, grade REAL, grade_source TEXT, previous_grade REAL, fmv_value REAL,
                fmv_last_updated TEXT, purchase_price REAL, notes TEXT, location TEXT, tags TEXT, job_id TEXT,
                capture_submission_id TEXT, primary_character TEXT, created_at TEXT, updated_at TEXT, deleted_at TEXT,
                change_seq INTEGER NOT NULL)""",
        )
        db.execSQL("CREATE INDEX ix_item_deleted ON collection_item(deleted_at)")
        db.execSQL("CREATE TABLE sync_state (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)")
        createOutbox(db)
    }

    private fun createOutbox(db: SQLiteDatabase) {
        db.execSQL(
            """CREATE TABLE outbox (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT NOT NULL UNIQUE, type TEXT NOT NULL, item_id TEXT,
                ids TEXT, fields TEXT, edited_at TEXT NOT NULL, before TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL)""",
        )
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        // Never drop rows or queued changes on an upgrade: add what is new and keep the rest.
        if (oldVersion < 2) {
            db.execSQL("ALTER TABLE collection_item ADD COLUMN location TEXT")
            db.execSQL("ALTER TABLE collection_item ADD COLUMN tags TEXT")
            createOutbox(db)
        }
        if (oldVersion < 3) db.execSQL("ALTER TABLE collection_item ADD COLUMN previous_grade REAL")
    }

    // ----------------------------------------------------------------------------------------- ownership

    /** The account this cache belongs to, or null when it has not been bound yet. */
    fun owner(): String? = readableDatabase.rawQuery("SELECT value FROM sync_state WHERE key = 'owner'", null).use {
        if (it.moveToFirst()) it.getString(0) else null
    }

    /**
     * Binds the cache to [ownerId]. A cache that already belongs to someone else, or any cache while signed out
     * (null), is wiped first (rows, cursor and queued changes), so one person's collection, or their unsent
     * changes, never reach the next account on this device. A cache with no owner yet adopts [ownerId].
     * Returns true if rows were wiped.
     */
    @Synchronized
    fun ensureOwner(ownerId: String?): Boolean {
        val current = owner()
        if (ownerId != null && current == null) {
            setOwner(ownerId)
            return false
        }
        if (ownerId != null && current == ownerId) return false
        reset()
        if (ownerId != null) setOwner(ownerId)
        return true
    }

    private fun setOwner(ownerId: String) {
        writableDatabase.insertWithOnConflict(
            "sync_state", null,
            ContentValues().apply { put("key", "owner"); put("value", ownerId) },
            SQLiteDatabase.CONFLICT_REPLACE,
        )
    }

    // ---------------------------------------------------------------------------------------------- pulling

    /** When the last pull from the node finished (epoch ms), or null if this cache has never synced. */
    fun lastSyncedEpochMs(): Long? = state("last_synced")?.toLongOrNull()

    @Synchronized
    fun markSynced(epochMs: Long) = putState("last_synced", epochMs.toString())

    /** Position in the server feed; 0 means "never synced". */
    fun cursor(): Long = readableDatabase.rawQuery("SELECT value FROM sync_state WHERE key = 'cursor'", null).use {
        if (it.moveToFirst()) it.getString(0).toLongOrNull() ?: 0L else 0L
    }

    /** Applies one feed page and its cursor atomically. Throws, changing nothing, if a row cannot be stored. */
    @Synchronized
    fun applyPage(page: CollectionChangesResponse) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            applyInTransaction(db, page)
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    /** Replaces the whole cache with the given pages (a full resync) atomically; waiting changes stay on top. */
    @Synchronized
    fun replaceAll(pages: List<CollectionChangesResponse>) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            db.delete("collection_item", null, null)
            db.delete("sync_state", "key = 'cursor'", null)
            pages.forEach { applyInTransaction(db, it) }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    private fun applyInTransaction(db: SQLiteDatabase, page: CollectionChangesResponse) {
        for (row in page.items) {
            require(row.id.isNotBlank()) { "collection row without an id" }
            val existing = db.rawQuery("SELECT change_seq FROM collection_item WHERE id = ?", arrayOf(row.id)).use {
                if (it.moveToFirst()) it.getLong(0) else null
            }
            // A repeated or older version of a row is ignored; only a newer position replaces it.
            if (existing != null && existing >= row.changeSeq) continue
            db.insertWithOnConflict("collection_item", null, row.toValues(), SQLiteDatabase.CONFLICT_REPLACE)
            rebase(db, row.id)
        }
        for (id in page.purged) db.delete("collection_item", "id = ?", arrayOf(id))
        val stored = db.rawQuery("SELECT value FROM sync_state WHERE key = 'cursor'", null).use {
            if (it.moveToFirst()) it.getString(0).toLongOrNull() ?: 0L else 0L
        }
        val next = maxOf(stored, page.cursor)
        db.insertWithOnConflict(
            "sync_state", null,
            ContentValues().apply { put("key", "cursor"); put("value", next.toString()) },
            SQLiteDatabase.CONFLICT_REPLACE,
        )
    }

    // ------------------------------------------------------------------------------------------- reading

    /**
     * The collection's live books (not in Recently deleted), ordered for display. Wanted comics are rows of the same
     * collection but are not books you have, so they are left out here and listed by [wanted] (the web does the same).
     */
    fun items(sort: SyncedSort): List<SyncedItem> {
        val order = when (sort) {
            SyncedSort.NEWEST -> "created_at DESC, id ASC"
            SyncedSort.OLDEST -> "created_at ASC, id ASC"
            SyncedSort.GRADE_HIGH -> "(grade IS NULL) ASC, grade DESC, id ASC"
            SyncedSort.GRADE_LOW -> "(grade IS NULL) ASC, grade ASC, id ASC"
            SyncedSort.VALUE_HIGH -> "(fmv_value IS NULL) ASC, fmv_value DESC, id ASC"
            SyncedSort.VALUE_LOW -> "(fmv_value IS NULL) ASC, fmv_value ASC, id ASC"
            SyncedSort.CHARACTER_AZ ->
                "(primary_character IS NULL OR primary_character = '') ASC, primary_character COLLATE NOCASE ASC, id ASC"
            SyncedSort.NAME_AZ, SyncedSort.NAME_ZA -> "id ASC"
        }
        val rows = query("deleted_at IS NULL AND state != ?", order, arrayOf(WISHLIST_STATE))
        return when (sort) {
            SyncedSort.NAME_AZ -> rows.sortedWith(Comparator<SyncedItem> { a, b -> naturalCompare(a.displayName, b.displayName) }.thenBy { it.id })
            SyncedSort.NAME_ZA -> rows.sortedWith(Comparator<SyncedItem> { a, b -> naturalCompare(b.displayName, a.displayName) }.thenBy { it.id })
            else -> rows
        }
    }

    /** The wantlist: live wanted comics, newest first (alpha plan M4.5). */
    fun wanted(): List<SyncedItem> = query("deleted_at IS NULL AND state = ?", "created_at DESC, id ASC", arrayOf(WISHLIST_STATE))

    /** Recently deleted, soonest to expire first (deleted longest ago). Removed wanted comics wait here too. */
    fun deleted(): List<SyncedItem> = query("deleted_at IS NOT NULL", "deleted_at ASC, id ASC")

    fun get(id: String): SyncedItem? = query("id = ?", "id", arrayOf(id)).firstOrNull()

    /** Number of live comics. */
    fun count(): Int = readableDatabase.rawQuery("SELECT COUNT(*) FROM collection_item WHERE deleted_at IS NULL", null)
        .use { if (it.moveToFirst()) it.getInt(0) else 0 }

    @Synchronized
    fun reset() {
        val db = writableDatabase
        db.beginTransaction()
        try {
            db.delete("collection_item", null, null)
            db.delete("sync_state", null, null)
            db.delete("outbox", null, null)
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    // ------------------------------------------------------------------------------ migration bookkeeping

    /** not_started, running, done or failed: where the one-time move of the old local collection stands. */
    fun migrationState(): String = state("migration") ?: "not_started"

    @Synchronized
    fun setMigrationState(value: String) = putState("migration", value)

    fun migrationReviewJson(): String? = state("migration_review")

    @Synchronized
    fun setMigrationReviewJson(value: String) = putState("migration_review", value)

    private fun state(key: String): String? =
        readableDatabase.rawQuery("SELECT value FROM sync_state WHERE key = ?", arrayOf(key)).use { if (it.moveToFirst()) it.getString(0) else null }

    private fun putState(key: String, value: String) {
        writableDatabase.insertWithOnConflict(
            "sync_state", null,
            ContentValues().apply { put("key", key); put("value", value) },
            SQLiteDatabase.CONFLICT_REPLACE,
        )
    }

    // ---------------------------------------------------------------------------------------------- outbox

    /** Runs [block] in one transaction on the writable database (used by the writer so a change and its queue entry land together). */
    @Synchronized
    internal fun <T> transaction(block: (SQLiteDatabase) -> T): T {
        val db = writableDatabase
        db.beginTransaction()
        try {
            val result = block(db)
            db.setTransactionSuccessful()
            return result
        } finally {
            db.endTransaction()
        }
    }

    internal fun insertPending(db: SQLiteDatabase, op: PendingOp) {
        db.insert(
            "outbox", null,
            ContentValues().apply {
                put("op_id", op.opId); put("type", op.type); put("item_id", op.itemId)
                put("ids", comicGraderJson.encodeToString(ListSerializer(String.serializer()), op.ids))
                put("fields", op.fields?.toString()); put("edited_at", op.editedAt)
                put("before", op.before?.toString()); put("attempts", op.attempts); put("created_at", op.createdAtEpochMs)
            },
        )
    }

    fun pending(): List<PendingOp> = readableDatabase.query("outbox", null, null, null, null, null, "seq ASC").use { c ->
        buildList { while (c.moveToNext()) add(c.toPending()) }
    }

    fun pendingCount(): Int = readableDatabase.rawQuery("SELECT COUNT(*) FROM outbox", null).use { if (it.moveToFirst()) it.getInt(0) else 0 }

    @Synchronized
    internal fun removePending(opId: String) {
        writableDatabase.delete("outbox", "op_id = ?", arrayOf(opId))
    }

    @Synchronized
    internal fun bumpAttempts(opIds: List<String>) {
        opIds.forEach { writableDatabase.execSQL("UPDATE outbox SET attempts = attempts + 1 WHERE op_id = ?", arrayOf(it)) }
    }

    /** Replaces a cached row with the node's version (an answer to a change we sent), then puts later waiting changes back on top. */
    @Synchronized
    internal fun replaceFromServer(row: ServerCollectionItem) {
        transaction { db ->
            val existing = db.rawQuery("SELECT change_seq FROM collection_item WHERE id = ?", arrayOf(row.id)).use {
                if (it.moveToFirst()) it.getLong(0) else null
            }
            if (existing != null && existing > row.changeSeq) return@transaction // a newer pull already arrived
            db.insertWithOnConflict("collection_item", null, row.toValues(), SQLiteDatabase.CONFLICT_REPLACE)
            rebase(db, row.id)
        }
    }

    /** Re-applies, in order, the changes still waiting for [itemId], so a row that just arrived does not undo them. */
    private fun rebase(db: SQLiteDatabase, itemId: String) {
        db.query("outbox", null, "item_id = ?", arrayOf(itemId), null, null, "seq ASC").use { c ->
            while (c.moveToNext()) applyLocally(db, c.toPending())
        }
    }

    /** The phone-side effect of one change; used when the change is made and again when a pulled row is rebased. */
    internal fun applyLocally(db: SQLiteDatabase, op: PendingOp) {
        when (op.type) {
            "delete" -> db.update(
                "collection_item",
                ContentValues().apply {
                    put("deleted_at", op.fields?.get("deleted_at")?.jsonPrimitive?.contentOrNull ?: java.time.Instant.ofEpochMilli(op.createdAtEpochMs).toString())
                },
                "id = ?", arrayOf(op.itemId),
            )
            "create" -> db.insertWithOnConflict("collection_item", null, createdRow(op), SQLiteDatabase.CONFLICT_IGNORE)
            "restore" -> db.update("collection_item", ContentValues().apply { putNull("deleted_at") }, "id = ?", arrayOf(op.itemId))
            "edit" -> db.update("collection_item", fieldValues(op.fields ?: JsonObject(emptyMap())), "id = ?", arrayOf(op.itemId))
            "purge" -> op.ids.forEach { db.delete("collection_item", "id = ? AND deleted_at IS NOT NULL", arrayOf(it)) }
            "empty" -> db.delete("collection_item", "deleted_at IS NOT NULL", null)
        }
    }

    /** Puts a refused change back the way it was, from the snapshot taken when it was made. */
    @Synchronized
    internal fun revert(op: PendingOp) {
        val before = op.before
        transaction { db ->
            when (op.type) {
                "delete" -> db.update("collection_item", ContentValues().apply { putNull("deleted_at") }, "id = ?", arrayOf(op.itemId))
                "restore" -> db.update(
                    "collection_item",
                    ContentValues().apply { put("deleted_at", (before as? JsonObject)?.get("deleted_at")?.jsonPrimitive?.contentOrNull) },
                    "id = ?", arrayOf(op.itemId),
                )
                "edit" -> if (before is JsonObject) db.update("collection_item", fieldValues(before), "id = ?", arrayOf(op.itemId))
                "create" -> db.delete("collection_item", "id = ?", arrayOf(op.itemId))
                "purge", "empty" -> (before as? kotlinx.serialization.json.JsonArray)?.forEach { snap ->
                    val item = comicGraderJson.decodeFromJsonElement(SyncedItem.serializer(), snap)
                    db.insertWithOnConflict("collection_item", null, item.toValues(), SQLiteDatabase.CONFLICT_REPLACE)
                }
            }
        }
    }

    /** The cached row for a comic created on the phone, from the create op's fields (the node's version replaces it). */
    private fun createdRow(op: PendingOp): ContentValues {
        val f = op.fields ?: JsonObject(emptyMap())
        fun str(name: String) = f[name]?.takeIf { it !is JsonNull }?.jsonPrimitive?.contentOrNull
        return ContentValues().apply {
            put("id", op.itemId); put("title", str("title") ?: ""); put("issue_number", str("issue_number")); put("publisher", str("publisher"))
            put("year", f["year"]?.takeIf { it !is JsonNull }?.jsonPrimitive?.contentOrNull?.toIntOrNull()); put("state", str("state") ?: "owned")
            put("grade", f["grade"]?.takeIf { it !is JsonNull }?.jsonPrimitive?.doubleOrNull); put("grade_source", str("grade_source"))
            put("created_at", str("created_at") ?: java.time.Instant.ofEpochMilli(op.createdAtEpochMs).toString())
            put("updated_at", str("created_at")); put("deleted_at", str("deleted_at")); put("change_seq", 0L)
        }
    }

    /** Column updates for a JSON object of editable fields (a JSON null clears the value). */
    private fun fieldValues(fields: JsonObject): ContentValues = ContentValues().apply {
        for ((name, value) in fields) {
            when (name) {
                "notes", "location", "state" -> if (value is JsonNull) putNull(name) else put(name, value.jsonPrimitive.content)
                "purchase_price" -> if (value is JsonNull) putNull(name) else put(name, value.jsonPrimitive.doubleOrNull)
                "tags" -> put(name, if (value is JsonNull) null else value.toString())
            }
        }
    }

    // ------------------------------------------------------------------------------------------ mapping

    private fun query(where: String, order: String, args: Array<String>? = null): List<SyncedItem> =
        readableDatabase.query("collection_item", null, where, args, null, null, order).use { c ->
            buildList(c.count) { while (c.moveToNext()) add(c.toItem()) }
        }

    private fun ServerCollectionItem.toValues() = ContentValues().apply {
        put("id", id); put("title", title); put("issue_number", issueNumber); put("publisher", publisher)
        put("year", year); put("gcd_issue_id", gcdIssueId); put("state", state); put("grade", grade)
        put("grade_source", gradeSource); put("previous_grade", previousGrade)
        put("fmv_value", fmvValue); put("fmv_last_updated", fmvLastUpdated)
        put("purchase_price", purchasePrice); put("notes", notes); put("location", location)
        put("tags", tags?.let { comicGraderJson.encodeToString(ListSerializer(String.serializer()), it) })
        put("job_id", jobId); put("capture_submission_id", captureSubmissionId); put("primary_character", primaryCharacter)
        put("created_at", createdAt); put("updated_at", updatedAt); put("deleted_at", deletedAt)
        put("change_seq", changeSeq)
    }

    private fun SyncedItem.toValues() = ContentValues().apply {
        put("id", id); put("title", title); put("issue_number", issueNumber); put("publisher", publisher)
        put("year", year); put("gcd_issue_id", gcdIssueId); put("state", state); put("grade", grade)
        put("grade_source", gradeSource); put("previous_grade", previousGrade)
        put("fmv_value", fmvValue); put("fmv_last_updated", fmvLastUpdated)
        put("purchase_price", purchasePrice); put("notes", notes); put("location", location)
        put("tags", comicGraderJson.encodeToString(ListSerializer(String.serializer()), tags))
        put("job_id", jobId); put("capture_submission_id", captureSubmissionId); put("primary_character", primaryCharacter)
        put("created_at", createdAt); put("updated_at", updatedAt); put("deleted_at", deletedAt)
        put("change_seq", changeSeq)
    }

    private fun Cursor.str(name: String): String? = getColumnIndexOrThrow(name).let { if (isNull(it)) null else getString(it) }
    private fun Cursor.int(name: String): Int? = getColumnIndexOrThrow(name).let { if (isNull(it)) null else getInt(it) }
    private fun Cursor.dbl(name: String): Double? = getColumnIndexOrThrow(name).let { if (isNull(it)) null else getDouble(it) }

    private fun Cursor.toItem() = SyncedItem(
        id = str("id")!!, title = str("title")!!, issueNumber = str("issue_number"), publisher = str("publisher"),
        year = int("year"), gcdIssueId = int("gcd_issue_id"), state = str("state") ?: "owned", grade = dbl("grade"),
        gradeSource = str("grade_source"), previousGrade = dbl("previous_grade"),
        fmvValue = dbl("fmv_value"), fmvLastUpdated = str("fmv_last_updated"),
        purchasePrice = dbl("purchase_price"), notes = str("notes"), location = str("location"),
        tags = str("tags")?.let { runCatching { comicGraderJson.decodeFromString(ListSerializer(String.serializer()), it) }.getOrNull() }.orEmpty(),
        jobId = str("job_id"), captureSubmissionId = str("capture_submission_id"), primaryCharacter = str("primary_character"),
        createdAt = str("created_at"), updatedAt = str("updated_at"), deletedAt = str("deleted_at"),
        changeSeq = getLong(getColumnIndexOrThrow("change_seq")),
    )

    private fun Cursor.toPending() = PendingOp(
        seq = getLong(getColumnIndexOrThrow("seq")), opId = str("op_id")!!, type = str("type")!!, itemId = str("item_id"),
        ids = str("ids")?.let { comicGraderJson.decodeFromString(ListSerializer(String.serializer()), it) }.orEmpty(),
        fields = str("fields")?.let { comicGraderJson.parseToJsonElement(it).jsonObject },
        editedAt = str("edited_at")!!,
        before = str("before")?.let { comicGraderJson.parseToJsonElement(it) },
        attempts = getInt(getColumnIndexOrThrow("attempts")),
        createdAtEpochMs = getLong(getColumnIndexOrThrow("created_at")),
    )

    companion object {
        private const val VERSION = 3
    }
}
