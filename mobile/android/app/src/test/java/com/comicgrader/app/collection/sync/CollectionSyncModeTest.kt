package com.comicgrader.app.collection.sync

import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.network.comicGraderJson
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory

/** The rollout switch (plan section 6b): the node says which mode this account is in; a debug build may override it. Written first. */
class CollectionSyncModeTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private fun store() = CollectionSyncModeStore.fromFile(tmp.root.resolve("mode.preferences_pb"))

    @Test
    fun nothingServedAndNoOverrideMeansOffSoNothingChangesUntilTheNodeSaysSo() = runBlocking {
        val s = store()
        assertNull(s.override.first())
        assertEquals(CollectionSyncMode.OFF, s.served.first())
    }

    @Test
    fun theServedModeIsRememberedForOfflineStarts() = runBlocking {
        val s = store()
        s.setServed(CollectionSyncMode.FULL)
        assertEquals(CollectionSyncMode.FULL, s.served.first())
    }

    @Test
    fun anOverrideIsRememberedAndNullFollowsTheNodeAgain() = runBlocking {
        val s = store()
        s.setOverride(CollectionSyncMode.READ_ONLY)
        assertEquals(CollectionSyncMode.READ_ONLY, s.override.first())
        s.setOverride(null)
        assertNull(s.override.first())
    }

    @Test
    fun releaseBuildsFollowTheNodeAndIgnoreAnyOverride() {
        assertEquals(CollectionSyncMode.FULL, effectiveMode(override = CollectionSyncMode.OFF, served = CollectionSyncMode.FULL, allowOverride = false))
        assertEquals(CollectionSyncMode.OFF, effectiveMode(override = CollectionSyncMode.FULL, served = CollectionSyncMode.OFF, allowOverride = false))
    }

    @Test
    fun debugBuildsUseTheOverrideWhenThereIsOneAndTheNodeOtherwise() {
        assertEquals(CollectionSyncMode.READ_ONLY, effectiveMode(CollectionSyncMode.READ_ONLY, CollectionSyncMode.FULL, allowOverride = true))
        assertEquals(CollectionSyncMode.FULL, effectiveMode(null, CollectionSyncMode.FULL, allowOverride = true))
        assertEquals(CollectionSyncMode.OFF, effectiveMode(null, CollectionSyncMode.OFF, allowOverride = true))
    }

    @Test
    fun unknownOrMissingValuesMeanOff() {
        assertEquals(CollectionSyncMode.OFF, CollectionSyncMode.parse(null))
        assertEquals(CollectionSyncMode.OFF, CollectionSyncMode.parse("turbo"))
        assertEquals(CollectionSyncMode.FULL, CollectionSyncMode.parse("FULL"))
        assertEquals(CollectionSyncMode.READ_ONLY, CollectionSyncMode.parse("read_only"))
        assertEquals(CollectionSyncMode.READ_ONLY, CollectionSyncMode.parse("READ_ONLY"))
    }

    @Test
    fun onlyFullWritesAndOffUsesTheLocalList() {
        assertFalse(CollectionSyncMode.OFF.usesServerCollection)
        assertTrue(CollectionSyncMode.READ_ONLY.usesServerCollection)
        assertTrue(CollectionSyncMode.FULL.usesServerCollection)
        assertTrue(CollectionSyncMode.READ_ONLY.screensReadOnly)
        assertFalse(CollectionSyncMode.FULL.screensReadOnly)
        assertTrue(CollectionSyncMode.FULL.writesEnabled)
        assertFalse(CollectionSyncMode.READ_ONLY.writesEnabled)
    }
}

@RunWith(AndroidJUnit4::class)
class CollectionSyncModeRepositoryTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val server = MockWebServer().also { it.start() }

    private fun api() = Retrofit.Builder().baseUrl(server.url("/")).client(OkHttpClient())
        .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType())).build()
        .create(CollectionSyncModeApi::class.java)

    private fun store() = CollectionSyncModeStore.fromFile(tmp.root.resolve("mode.preferences_pb"))

    private fun reply(body: String, code: Int = 200) =
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body))

    @Test
    fun aRefreshStoresWhatTheNodeSaid() = runBlocking {
        val s = store()
        reply("""{"mode":"full","reads":true,"writes":true}""")
        val repo = CollectionSyncModeRepository(api(), s)
        assertEquals(CollectionSyncMode.FULL, repo.refresh())
        assertEquals(CollectionSyncMode.FULL, s.served.first())
        assertEquals("/api/collection/sync-mode", server.takeRequest().path)
    }

    @Test
    fun theNodeCanTakeAPhoneBackToOff() = runBlocking {
        val s = store()
        s.setServed(CollectionSyncMode.FULL)
        reply("""{"mode":"off","reads":false,"writes":false}""")
        assertEquals(CollectionSyncMode.OFF, CollectionSyncModeRepository(api(), s).refresh())
        assertEquals(CollectionSyncMode.OFF, s.served.first())
    }

    @Test
    fun anUnknownModeIsTreatedAsOff() = runBlocking {
        val s = store()
        reply("""{"mode":"turbo"}""")
        assertEquals(CollectionSyncMode.OFF, CollectionSyncModeRepository(api(), s).refresh())
    }

    @Test
    fun aFailureKeepsTheLastKnownModeAndNeverEscalates() = runBlocking {
        val s = store()
        s.setServed(CollectionSyncMode.READ_ONLY)
        val repo = CollectionSyncModeRepository(api(), s)
        reply("oops", code = 500)
        assertEquals(CollectionSyncMode.READ_ONLY, repo.refresh())
        server.shutdown()
        assertEquals(CollectionSyncMode.READ_ONLY, repo.refresh())
        assertEquals(CollectionSyncMode.READ_ONLY, s.served.first())
    }

    @Test
    fun malformedJsonKeepsTheLastKnownMode() = runBlocking {
        val s = store()
        s.setServed(CollectionSyncMode.FULL)
        reply("""{"mode":""")
        assertEquals(CollectionSyncMode.FULL, CollectionSyncModeRepository(api(), s).refresh())
    }
}
