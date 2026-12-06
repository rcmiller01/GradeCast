package com.comicgrader.app.auth

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class IdentityRepositoryTest {

    @get:Rule
    val tmp = TemporaryFolder()

    private fun storeFile(): File = File(tmp.root, "identity.preferences_pb")

    @Test
    fun `uuid persists across repository recreation`() = runBlocking {
        val jobA = SupervisorJob()
        val scopeA = CoroutineScope(jobA + Dispatchers.IO)
        val first = IdentityRepository.fromFile(storeFile(), scopeA).getOrCreateInstallId()
        // Release the first instance, then recreate over the same file to
        // simulate a process restart. cancelAndJoin waits for DataStore to
        // unregister its file guard.
        jobA.cancelAndJoin()
        val scopeB = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            val second = IdentityRepository.fromFile(storeFile(), scopeB).getOrCreateInstallId()
            assertEquals(first, second)
        } finally {
            scopeB.cancel()
        }
    }

    @Test
    fun `distinct stores get distinct uuids in uuid format`() = runBlocking {
        val a = IdentityRepository.fromFile(File(tmp.root, "a.preferences_pb")).getOrCreateInstallId()
        val b = IdentityRepository.fromFile(File(tmp.root, "b.preferences_pb")).getOrCreateInstallId()
        assertNotEquals(a, b)
        val uuidRegex = Regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
        assertTrue(uuidRegex.matches(a))
        assertTrue(DevIdentityProvider(IdentityRepository.fromFile(File(tmp.root, "c.preferences_pb"))).isDevFallback)
    }

    @Test
    fun `concurrent creators converge on one id`() = runBlocking {
        val repo = IdentityRepository.fromFile(storeFile())
        val ids = (1..8).map {
            async(Dispatchers.IO) { repo.getOrCreateInstallId() }
        }.awaitAll()
        assertEquals(ids.toSet().size, 1)
    }
}
