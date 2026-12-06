package com.comicgrader.app.collection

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

private val Context.collectionSortDataStore: DataStore<Preferences> by preferencesDataStore(name = "collection_sort")

/** The chosen Collection sort, remembered on this device. */
class CollectionSortStore(private val dataStore: DataStore<Preferences>) {

    val sort: Flow<CollectionSort> = dataStore.data.map { CollectionSort.parse(it[KEY]) }

    suspend fun set(sort: CollectionSort) {
        dataStore.edit { it[KEY] = sort.name }
    }

    companion object {
        private val KEY = stringPreferencesKey("collection_sort")

        fun fromContext(context: Context): CollectionSortStore =
            CollectionSortStore(context.applicationContext.collectionSortDataStore)

        /** Test factory backed by an arbitrary file (tmp directory). */
        fun fromFile(
            file: File,
            scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
        ): CollectionSortStore =
            CollectionSortStore(PreferenceDataStoreFactory.create(scope = scope, produceFile = { file }))
    }
}
