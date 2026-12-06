package com.comicgrader.app.auth

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Test

class BearerIdentityProviderTest {
    private fun tokens(access: String = "access-1", refresh: String = "refresh-1") =
        StoredAuthTokens(access, refresh, "user-1", 1234L)

    @Test
    fun `release provider sends bearer only and follows token rotation`() {
        val store = InMemoryAuthTokenStore(tokens())
        val provider = BearerIdentityProvider(store)

        assertEquals(
            listOf(AuthHeader("Authorization", "Bearer access-1")),
            provider.authHeaders(),
        )
        assertFalse(provider.isDevFallback)

        store.save(tokens(access = "access-2", refresh = "refresh-2"))
        assertEquals(
            listOf(AuthHeader("Authorization", "Bearer access-2")),
            provider.authHeaders(),
        )
    }

    @Test
    fun `missing release session fails closed`() {
        val provider = BearerIdentityProvider(InMemoryAuthTokenStore())
        assertThrows(AuthenticationRequiredException::class.java) { provider.authHeaders() }
    }
}
