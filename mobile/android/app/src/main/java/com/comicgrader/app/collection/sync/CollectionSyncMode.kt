package com.comicgrader.app.collection.sync

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.serialization.Serializable
import retrofit2.http.GET

/**
 * Which collection the screens read (plan section 6b). [OFF] is the device's own local list. It is the phone's fallback until the
 * node first answers, and what an unreadable answer means, so an error never turns sync on. The node decides per account
 * (`GET /api/collection/sync-mode`); since alpha plan M4.3 its compose files default every account to [FULL], with a per-account
 * switch to turn one off. A debug build may override it from Settings for testing. The node also enforces it: a phone that is
 * Off or Read-only is refused writes.
 */
enum class CollectionSyncMode {
    OFF,
    READ_ONLY,
    FULL,
    ;

    val usesServerCollection: Boolean get() = this != OFF

    /** Read-only mode, and any synced mode without the write path, shows the node's collection without letting the phone change it. */
    val screensReadOnly: Boolean get() = usesServerCollection && !writesEnabled

    /** Full sync: changes made on the phone are queued and sent to the node. */
    val writesEnabled: Boolean get() = this == FULL && FULL_WRITES_AVAILABLE

    companion object {
        /** The write path (outbox and /api/collection/ops) exists from phase 3. */
        const val FULL_WRITES_AVAILABLE = true

        /** Unknown or missing values mean Off, never a higher mode. */
        fun parse(value: String?): CollectionSyncMode =
            value?.trim()?.uppercase()?.let { v -> values().firstOrNull { it.name == v } } ?: OFF
    }
}

/** Release builds follow the node. A debug build uses its own override when it has one, and the node otherwise. */
fun effectiveMode(override: CollectionSyncMode?, served: CollectionSyncMode, allowOverride: Boolean): CollectionSyncMode =
    if (allowOverride && override != null) override else served

private val Context.collectionSyncModeDataStore: DataStore<Preferences> by preferencesDataStore(name = "collection_sync_mode")

class CollectionSyncModeStore(private val dataStore: DataStore<Preferences>) {
    /** A debug build's own choice; null means follow the node. */
    val override: Flow<CollectionSyncMode?> = dataStore.data.map { prefs -> prefs[OVERRIDE_KEY]?.let(CollectionSyncMode::parse) }

    /** The mode the node last told this phone (kept for offline starts); Off until it has said anything. */
    val served: Flow<CollectionSyncMode> = dataStore.data.map { CollectionSyncMode.parse(it[SERVED_KEY]) }

    suspend fun setOverride(mode: CollectionSyncMode?) {
        dataStore.edit { if (mode == null) it.remove(OVERRIDE_KEY) else it[OVERRIDE_KEY] = mode.name }
    }

    suspend fun setServed(mode: CollectionSyncMode) {
        dataStore.edit { it[SERVED_KEY] = mode.name }
    }

    companion object {
        // The old single key held a debug choice; it now means the override, so a device that picked a mode keeps it.
        private val OVERRIDE_KEY = stringPreferencesKey("collection_sync_mode")
        private val SERVED_KEY = stringPreferencesKey("collection_sync_mode_served")

        fun fromContext(context: Context): CollectionSyncModeStore =
            CollectionSyncModeStore(context.applicationContext.collectionSyncModeDataStore)

        fun fromFile(
            file: File,
            scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
        ): CollectionSyncModeStore =
            CollectionSyncModeStore(PreferenceDataStoreFactory.create(scope = scope, produceFile = { file }))
    }
}

interface CollectionSyncModeApi {
    @GET("api/collection/sync-mode")
    suspend fun mode(): SyncModeResponse
}

@Serializable
data class SyncModeResponse(val mode: String, val reads: Boolean = false, val writes: Boolean = false)

/**
 * Asks the node which mode this account is in and remembers the answer. A failed or unreadable answer keeps the last known
 * mode: an error never turns sync on, and never turns it off either.
 */
class CollectionSyncModeRepository(
    private val api: CollectionSyncModeApi,
    private val store: CollectionSyncModeStore,
) {
    suspend fun refresh(): CollectionSyncMode = try {
        val mode = CollectionSyncMode.parse(api.mode().mode)
        store.setServed(mode)
        mode
    } catch (e: CancellationException) {
        throw e
    } catch (_: Exception) {
        store.served.first()
    }
}
