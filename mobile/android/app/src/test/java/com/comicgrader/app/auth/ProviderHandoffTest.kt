package com.comicgrader.app.auth

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.security.SecureRandom

/**
 * The browser hand-off for Apple (M5b contract, mobile/wire_contract_v1.md, "Routes the Android app calls"): a random verifier,
 * challenge = base64url(sha256(verifier)) without padding, the hand-off page's address, which return address the
 * build asks for, and reading the code from the app's return address.
 */
class ProviderHandoffTest {
    @Test
    fun `the challenge is base64url sha256 of the verifier without padding (RFC 7636 appendix B)`() {
        assertEquals(
            "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
            ProviderHandoff.challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"),
        )
    }

    @Test
    fun `a verifier is 32 random bytes in base64url, 43 characters, no padding`() {
        val first = ProviderHandoff.newVerifier(SecureRandom())
        val second = ProviderHandoff.newVerifier(SecureRandom())
        assertEquals(43, first.length)
        assertTrue(first.matches(Regex("[A-Za-z0-9_-]{43}")))
        assertNotEquals(first, second)
    }

    @Test
    fun `the beta build asks to come back to the beta app, every other build to the app`() {
        assertEquals("android-beta", ProviderHandoff.returnApp("com.comicgrader.app.beta"))
        assertEquals("android", ProviderHandoff.returnApp("com.comicgrader.app"))
    }

    @Test
    fun `the hand-off page address carries the provider, the challenge and the app`() {
        assertEquals(
            "https://web.example.invalid/auth/provider-handoff?provider=apple&challenge=abc-_x&app=android-beta",
            ProviderHandoff.startUrl("https://web.example.invalid/", "apple", "abc-_x", "android-beta"),
        )
        // A base without its trailing slash still makes one address.
        assertEquals(
            "https://audit.example/auth/provider-handoff?provider=apple&challenge=c&app=android",
            ProviderHandoff.startUrl("https://audit.example", "apple", "c", "android"),
        )
    }

    @Test
    fun `the code is read from this app's own return address only`() {
        val id = "com.comicgrader.app.beta"
        assertEquals("one-time-1", ProviderHandoff.returnCode("com.comicgrader.app.beta://signin?code=one-time-1", id))
        assertEquals("a b", ProviderHandoff.returnCode("com.comicgrader.app.beta://signin?code=a%20b", id))
        assertNull(ProviderHandoff.returnCode("com.comicgrader.app://signin?code=one-time-1", id))       // the other build
        assertNull(ProviderHandoff.returnCode("com.comicgrader.app.beta://retake?code=one-time-1", id))  // wrong host
        assertNull(ProviderHandoff.returnCode("com.comicgrader.app.beta://signin", id))                  // no code
        assertNull(ProviderHandoff.returnCode("com.comicgrader.app.beta://signin?code=", id))            // empty code
        assertNull(ProviderHandoff.returnCode("https://signin/?code=one-time-1", id))
        assertNull(ProviderHandoff.returnCode("not a uri at all ::", id))
        assertNull(ProviderHandoff.returnCode(null, id))
    }
}
