package com.comicgrader.app.collection.sync

import java.io.IOException
import kotlinx.coroutines.CancellationException
import retrofit2.HttpException

/** DISABLED: the node has turned collection sync off for this account (403 collection_sync_disabled), which is not a sign-in problem. */
enum class SyncFailure { OFFLINE, UNAUTHORIZED, SERVER, BAD_RESPONSE, DISABLED }

sealed class SyncResult {
    data class Synced(val pages: Int, val rows: Int) : SyncResult()
    data class Failed(val reason: SyncFailure, val message: String? = null) : SyncResult()
}

/**
 * Pulls the server collection into [SyncedCollectionDb]. Each page is applied (with its cursor) before the
 * next is requested, so an interruption keeps everything already received and the next run resumes there.
 */
class CollectionSyncer(
    private val api: CollectionChangesApi,
    private val db: SyncedCollectionDb,
    /** Who is signed in now (null when nobody is). The cache is wiped when this changes or goes away. */
    private val owner: () -> String? = { DEFAULT_OWNER },
    /** Stamps a finished pull, so a screen can say when the list was last current. */
    private val clock: () -> Long = System::currentTimeMillis,
) {
    /** Returns a failure to report when nobody is signed in; otherwise binds the cache to the current account. */
    private fun bindOwner(): SyncResult.Failed? {
        val current = owner()
        db.ensureOwner(current)
        return if (current == null) SyncResult.Failed(SyncFailure.UNAUTHORIZED, "signed out") else null
    }

    suspend fun sync(): SyncResult {
        bindOwner()?.let { return it }
        var pages = 0
        var rows = 0
        var cursor = db.cursor()
        repeat(MAX_PAGES) {
            val page = when (val got = fetch(cursor)) {
                is Fetched.Page -> got.page
                is Fetched.Error -> return got.failure
            }
            try {
                db.applyPage(page)
            } catch (e: Exception) {
                return SyncResult.Failed(SyncFailure.BAD_RESPONSE, e.message)
            }
            pages++
            rows += page.items.size
            val advanced = page.cursor > cursor
            cursor = maxOf(cursor, page.cursor)
            if (!page.hasMore) {
                db.markSynced(clock())
                return SyncResult.Synced(pages, rows)
            }
            // A server that says "more" without moving the cursor would loop forever.
            if (!advanced) return SyncResult.Failed(SyncFailure.BAD_RESPONSE, "cursor did not advance")
        }
        return SyncResult.Failed(SyncFailure.BAD_RESPONSE, "too many pages")
    }

    /** Rebuilds the cache from cursor 0. The old cache is replaced only once every page has arrived. */
    suspend fun fullResync(): SyncResult {
        bindOwner()?.let { return it }
        val received = ArrayList<CollectionChangesResponse>()
        var cursor = 0L
        var rows = 0
        repeat(MAX_PAGES) {
            val page = when (val got = fetch(cursor)) {
                is Fetched.Page -> got.page
                is Fetched.Error -> return got.failure
            }
            received += page
            rows += page.items.size
            val advanced = page.cursor > cursor
            cursor = maxOf(cursor, page.cursor)
            if (!page.hasMore) {
                return try {
                    db.replaceAll(received)
                    db.markSynced(clock())
                    SyncResult.Synced(received.size, rows)
                } catch (e: Exception) {
                    SyncResult.Failed(SyncFailure.BAD_RESPONSE, e.message)
                }
            }
            if (!advanced) return SyncResult.Failed(SyncFailure.BAD_RESPONSE, "cursor did not advance")
        }
        return SyncResult.Failed(SyncFailure.BAD_RESPONSE, "too many pages")
    }

    private sealed class Fetched {
        data class Page(val page: CollectionChangesResponse) : Fetched()
        data class Error(val failure: SyncResult.Failed) : Fetched()
    }

    private suspend fun fetch(cursor: Long): Fetched = try {
        Fetched.Page(api.changes(cursor, CollectionChangesApi.PAGE_SIZE))
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        Fetched.Error(e.toSyncFailure())
    }

    private companion object {
        const val DEFAULT_OWNER = "owner"
        const val MAX_PAGES = 10_000
    }
}

/** Maps a network or conversion error to the reason the screens report. */
internal fun Exception.toSyncFailure(): SyncResult.Failed = when (this) {
    is HttpException -> SyncResult.Failed(
        when {
            code() == 403 && isSyncDisabled() -> SyncFailure.DISABLED
            code() == 401 || code() == 403 -> SyncFailure.UNAUTHORIZED
            else -> SyncFailure.SERVER
        },
        "HTTP ${code()}",
    )
    is IOException -> SyncResult.Failed(SyncFailure.OFFLINE, message)
    // kotlinx.serialization errors and anything else the converter throws.
    else -> SyncResult.Failed(SyncFailure.BAD_RESPONSE, message)
}

private fun HttpException.isSyncDisabled(): Boolean =
    runCatching { response()?.errorBody()?.string()?.contains("collection_sync_disabled") == true }.getOrDefault(false)
