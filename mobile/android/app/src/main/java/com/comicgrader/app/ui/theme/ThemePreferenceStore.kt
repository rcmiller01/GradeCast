package com.comicgrader.app.ui.theme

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
import kotlinx.coroutines.flow.map

private val Context.themeDataStore: DataStore<Preferences> by preferencesDataStore(name = "theme")

/**
 * The Dark / Light / System choice from Settings -> Appearance, saved on this device only.
 * System is the default and is stored as "no value", so clearing the choice is just removing the key.
 */
class ThemePreferenceStore(private val dataStore: DataStore<Preferences>) {

    val preference: Flow<ThemePreference> = dataStore.data.map { parse(it[KEY]) }

    suspend fun set(preference: ThemePreference) {
        dataStore.edit {
            if (preference == ThemePreference.SYSTEM) it.remove(KEY) else it[KEY] = preference.name
        }
    }

    companion object {
        private val KEY = stringPreferencesKey("theme_preference")

        /** Anything unknown or unreadable falls back to System rather than failing. */
        fun parse(value: String?): ThemePreference =
            ThemePreference.values().firstOrNull { it.name == value && it != ThemePreference.SYSTEM }
                ?: ThemePreference.SYSTEM

        fun fromContext(context: Context): ThemePreferenceStore =
            ThemePreferenceStore(context.applicationContext.themeDataStore)

        /** Test factory backed by an arbitrary file (tmp directory). */
        fun fromFile(
            file: File,
            scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
        ): ThemePreferenceStore =
            ThemePreferenceStore(PreferenceDataStoreFactory.create(scope = scope, produceFile = { file }))
    }
}
