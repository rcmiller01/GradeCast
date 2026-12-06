package com.comicgrader.app.auth

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.first
import java.io.File

private val INSTALL_ID_KEY = stringPreferencesKey("install_uuid")

// One DataStore per process, keyed to the application context.
private val Context.identityDataStore: DataStore<Preferences> by preferencesDataStore(
    name = "identity"
)

/**
 * Owns the per-install UUID. Created once per process against the app
 * Context's DataStore; tests create instances against a tmp-directory file.
 */
class IdentityRepository(private val dataStore: DataStore<Preferences>) {

    /** Returns the stable install UUID, generating and persisting it on first use. */
    suspend fun getOrCreateInstallId(): String {
        dataStore.data.first()[INSTALL_ID_KEY]?.let { return it }
        val fresh = DevIdentityProvider.newUuid()
        var winner = fresh
        dataStore.edit { prefs ->
            val existing = prefs[INSTALL_ID_KEY]
            // Another writer may have won the race; keep whichever landed first.
            winner = existing ?: fresh
            if (existing == null) prefs[INSTALL_ID_KEY] = fresh
        }
        return winner
    }

    companion object {
        /** App-scoped repository backed by the singleton context DataStore. */
        fun fromContext(context: Context): IdentityRepository =
            IdentityRepository(context.applicationContext.identityDataStore)

        /** Test factory backed by an arbitrary file (tmp directory). */
        fun fromFile(
            file: File,
            scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
        ): IdentityRepository =
            IdentityRepository(
                PreferenceDataStoreFactory.create(scope = scope, produceFile = { file })
            )
    }
}
