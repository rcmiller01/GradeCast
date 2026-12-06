package com.comicgrader.app.auth

import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

/**
 * The account calls the Android app makes besides sign-in (alpha plan M4.1; gaps G3, G4 and G18).
 *
 * Sign-up with an invite code and the versions of the terms the person read; the two emailed links
 * (confirm and reset) are opened on the web; signing out everywhere and deleting the account need the
 * signed-in token and clear it here when they succeed. A refusal shows the server's own words.
 */
class AccountClientTest {
    private lateinit var server: MockWebServer
    private lateinit var store: InMemoryAuthTokenStore

    @Before
    fun setUp() {
        server = MockWebServer(); server.start()
        store = InMemoryAuthTokenStore()
    }

    @After
    fun tearDown() = server.shutdown()

    private fun client() = AccountClient(server.url("/").toString(), store)

    private fun signedIn() = store.save(StoredAuthTokens("access-1", "refresh-1", "u1", 4_000_000_000L))

    @Test
    fun `sign-up sends the code and the versions of the terms that were read`() = runTest {
        server.enqueue(MockResponse().setResponseCode(201).setBody(
            """{"verification_required":true,"message":"Account created. Follow the link we emailed you, then sign in."}"""))
        val outcome = client().register("sam@example.com", "Sam-pass-123", " GC-ABCD-EFGH-JKLM ",
            SignUpConsent(termsVersion = "t1", privacyVersion = "p1", trainingOptIn = false))
        assertTrue(outcome.verificationRequired)
        assertEquals("Account created. Follow the link we emailed you, then sign in.", outcome.message)
        val request = server.takeRequest()
        assertEquals("/api/auth/register", request.path)
        val sent = Json.parseToJsonElement(request.body.readUtf8()).jsonObject
        assertEquals("GC-ABCD-EFGH-JKLM", sent["invite_code"]!!.jsonPrimitive.content)
        assertEquals("t1", sent["accepted_terms_version"]!!.jsonPrimitive.content)
        assertEquals("p1", sent["accepted_privacy_version"]!!.jsonPrimitive.content)
        assertFalse(sent["training_opt_in"]!!.jsonPrimitive.boolean)
        assertNull(store.load())                                   // no tokens until the emailed link is followed
    }

    @Test
    fun `a refusal shows the server's own words`() = runTest {
        server.enqueue(MockResponse().setResponseCode(400).setBody(
            """{"detail":{"code":"invite_invalid","message":"This invite code is not valid. Ask for a new one."}}"""))
        server.enqueue(MockResponse().setResponseCode(400).setBody("""{"detail":"Email already registered"}"""))
        server.enqueue(MockResponse().setResponseCode(502).setBody("<html>bad gateway</html>"))
        val consent = SignUpConsent("t1", "p1", false)
        for (expected in listOf("This invite code is not valid. Ask for a new one.", "Email already registered",
                                "The account was not created.")) {
            try {
                client().register("sam@example.com", "Sam-pass-123", "GC-AAAA-BBBB-CCCC", consent)
                fail("expected a refusal")
            } catch (refusal: AccountRefused) {
                assertEquals(expected, refusal.message)
            }
        }
    }

    @Test
    fun `the terms in force come with their versions and whether sign-up is open`() = runTest {
        server.enqueue(MockResponse().setBody("""{"ready":false,"documents":[
            {"name":"terms","title":"Terms of Use","version":"2026-11-10-draft1","status":"draft"},
            {"name":"privacy","title":"Privacy Notice","version":"2026-11-11-draft4","status":"draft"}]}"""))
        val legal = client().legal()
        assertFalse(legal.ready)
        assertEquals(listOf("terms", "privacy"), legal.documents.map { it.name })
        assertEquals("2026-11-10-draft1", legal.documents.first().version)
    }

    @Test
    fun `the two emailed links are asked for by address`() = runTest {
        server.enqueue(MockResponse().setBody("""{"message":"If that address has an account, a link is on its way."}"""))
        server.enqueue(MockResponse().setBody("""{"message":"If that address has an account, a link is on its way."}"""))
        assertEquals("If that address has an account, a link is on its way.", client().requestPasswordReset(" sam@example.com "))
        client().resendVerification("sam@example.com")
        val reset = server.takeRequest()
        assertEquals("/api/auth/password-reset/request", reset.path)
        assertEquals("""{"email":"sam@example.com"}""", reset.body.readUtf8())
        assertEquals("/api/auth/resend-verification", server.takeRequest().path)
    }

    @Test
    fun `signing out everywhere uses the token, then forgets it`() = runTest {
        signedIn()
        server.enqueue(MockResponse().setBody("""{"message":"Signed out everywhere."}"""))
        client().signOutEverywhere()
        val request = server.takeRequest()
        assertEquals("/api/auth/logout-all", request.path)
        assertEquals("Bearer access-1", request.getHeader("Authorization"))
        assertNull(store.load())
    }

    @Test
    fun `deleting the account needs the password, and a wrong one keeps the account signed in`() = runTest {
        signedIn()
        server.enqueue(MockResponse().setResponseCode(401).setBody(
            """{"detail":{"code":"wrong_password","message":"That password is not right."}}"""))
        try {
            client().deleteAccount("nope")
            fail("expected a refusal")
        } catch (refusal: AccountRefused) {
            assertEquals("That password is not right.", refusal.message)
        }
        assertNotNull(store.load())
        server.enqueue(MockResponse().setBody("""{"message":"Your account and everything in it have been deleted."}"""))
        assertEquals("Your account and everything in it have been deleted.", client().deleteAccount("Sam-pass-123"))
        server.takeRequest()
        val request = server.takeRequest()
        assertEquals("/api/auth/delete-account", request.path)
        assertEquals("Bearer access-1", request.getHeader("Authorization"))
        assertEquals("""{"password":"Sam-pass-123"}""", request.body.readUtf8())
        assertNull(store.load())
    }

    @Test
    fun `an account without a password is deleted by typing DELETE, with the token`() = runTest {
        signedIn()
        server.enqueue(MockResponse().setBody("""{"message":"Your account and everything in it have been deleted."}"""))
        assertEquals("Your account and everything in it have been deleted.", client().deleteAccountConfirmed())
        val request = server.takeRequest()
        assertEquals("/api/auth/delete-account", request.path)
        assertEquals("Bearer access-1", request.getHeader("Authorization"))
        assertEquals("""{"confirm":"DELETE"}""", request.body.readUtf8())
        assertNull(store.load())
    }

    @Test
    fun `a refused DELETE keeps the account signed in and shows the server's words`() = runTest {
        signedIn()
        server.enqueue(MockResponse().setResponseCode(400).setBody("""{"detail":"Type DELETE to confirm."}"""))
        try {
            client().deleteAccountConfirmed()
            fail("expected a refusal")
        } catch (refusal: AccountRefused) {
            assertEquals("Type DELETE to confirm.", refusal.message)
        }
        assertNotNull(store.load())
    }

    @Test
    fun `whether the account has a password comes from me, and an absent field means it has one`() = runTest {
        signedIn()
        server.enqueue(MockResponse().setBody("""{"sub":"u1","email":"sam@example.com","has_password":false}"""))
        server.enqueue(MockResponse().setBody("""{"sub":"u1","email":"sam@example.com","has_password":true}"""))
        server.enqueue(MockResponse().setBody("""{"sub":"u1","email":"sam@example.com"}"""))
        server.enqueue(MockResponse().setResponseCode(502).setBody("<html>bad gateway</html>"))
        assertFalse(client().hasPassword())
        assertTrue(client().hasPassword())
        assertTrue(client().hasPassword())                         // an older server, or the Cognito answer
        assertTrue(client().hasPassword())                         // out of reach: ask for the password as before
        val request = server.takeRequest()
        assertEquals("GET", request.method)
        assertEquals("/api/auth/me", request.path)
        assertEquals("Bearer access-1", request.getHeader("Authorization"))
    }

    @Test
    fun `the plan and the email choice go through the app's signed-in client when it is given`() = runTest {
        // The app's client adds whichever identity the build uses (a token, or the development identity in a
        // debug build) and refreshes an expired token itself; nothing needs to be stored here.
        val signedInClient = okhttp3.OkHttpClient.Builder().addInterceptor { chain ->
            chain.proceed(chain.request().newBuilder().header("X-User-Id", "dev-user").build())
        }.build()
        val client = AccountClient(server.url("/").toString(), store, signedIn = signedInClient)
        server.enqueue(MockResponse().setBody("""{"tier":"free","operator":false}"""))
        server.enqueue(MockResponse().setBody("""{"enabled":true,"available":false}"""))
        assertEquals("free", client.entitlement().tier)
        assertTrue(client.resultEmail().enabled)
        for (request in listOf(server.takeRequest(), server.takeRequest())) {
            assertEquals("dev-user", request.getHeader("X-User-Id"))
            assertNull(request.getHeader("Authorization"))
        }
    }

    @Test
    fun `the plan shows the tier and the included books left`() = runTest {
        signedIn()
        server.enqueue(MockResponse().setBody(
            """{"tier":"free","tier_expires_at":null,"operator":false,"hosted_books":{"granted":10,"used":3,"remaining":7},"own_key":{"saved":false}}"""))
        val plan = client().entitlement()
        assertEquals("free", plan.tier)
        assertFalse(plan.operator)
        assertEquals(7, plan.hostedBooks?.remaining)
        assertEquals("Bearer access-1", server.takeRequest().getHeader("Authorization"))
    }
}
