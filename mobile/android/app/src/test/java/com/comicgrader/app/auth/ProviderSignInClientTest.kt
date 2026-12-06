package com.comicgrader.app.auth

import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

/**
 * Sign in with Google and Apple (M5b contract, mobile/wire_contract_v1.md, "Routes the Android app calls"): which providers
 * /api/auth/status turns on, the Google token route and the hand-off redeem route, the 409 `signup_required`
 * answer, a refusal in the server's own words, and the tokens stored exactly as a password sign-in stores them.
 */
class ProviderSignInClientTest {
    private lateinit var server: MockWebServer
    private lateinit var store: InMemoryAuthTokenStore

    @Before
    fun setUp() {
        server = MockWebServer(); server.start()
        store = InMemoryAuthTokenStore()
    }

    @After
    fun tearDown() = server.shutdown()

    private fun auth() = AuthenticationClient(server.url("/").toString(), store)
    private fun account() = AccountClient(server.url("/").toString(), store)
    private fun sent(): JsonObject = Json.parseToJsonElement(server.takeRequest().body.readUtf8()).jsonObject

    private val tokens = """{"access_token":"a1","refresh_token":"r1","expires_in":900,"user":{"sub":"u7","email":"sam@example.com"}}"""
    private val signupRequired =
        """{"detail":{"code":"signup_required","message":"Enter your invite code to create an account.","email":"sam@example.com"}}"""

    // --- /api/auth/status ---

    @Test
    fun `status with both providers on gives the Google client id and turns Apple on`() = runTest {
        server.enqueue(MockResponse().setBody("""{"support_email":"help@example.com","providers":{
            "google":{"enabled":true,"client_id":"web-client.apps.googleusercontent.com"},
            "apple":{"enabled":true,"services_id":"com.comicgrader.web","redirect_uri":"https://audit.example/auth/provider-return"}}}"""))
        val status = account().status()
        assertEquals("/api/auth/status", server.takeRequest().path)
        assertEquals("help@example.com", status.supportEmail)
        assertEquals("web-client.apps.googleusercontent.com", status.googleClientId())
        assertTrue(status.appleEnabled())
    }

    @Test
    fun `status from a server without providers turns both off`() = runTest {
        server.enqueue(MockResponse().setBody("""{"support_email":null}"""))
        val status = account().status()
        assertNull(status.googleClientId())
        assertFalse(status.appleEnabled())
    }

    @Test
    fun `a disabled provider, or Google without a client id, stays off`() = runTest {
        server.enqueue(MockResponse().setBody("""{"providers":{"google":{"enabled":false,"client_id":"x"},"apple":{"enabled":false}}}"""))
        val off = account().status()
        assertNull(off.googleClientId())
        assertFalse(off.appleEnabled())
        server.enqueue(MockResponse().setBody("""{"providers":{"google":{"enabled":true,"client_id":"  "}}}"""))
        assertNull(account().status().googleClientId())
    }

    @Test
    fun `status that cannot be read turns both off and shows no help address`() = runTest {
        server.enqueue(MockResponse().setResponseCode(502).setBody("<html>bad gateway</html>"))
        val status = account().status()
        assertNull(status.googleClientId())
        assertFalse(status.appleEnabled())
        assertNull(status.supportEmail)
    }

    // --- Google: POST /api/auth/provider/google ---

    @Test
    fun `Google sends the token, the raw nonce, the device and android, and stores the tokens as a password sign-in does`() = runTest {
        server.enqueue(MockResponse().setBody(tokens))
        val outcome = auth().signInWithProvider("google", idToken = "google-id-token", nonce = "raw-nonce", deviceId = "install-1")

        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/api/auth/provider/google", request.path)
        val body = Json.parseToJsonElement(request.body.readUtf8()).jsonObject
        assertEquals("google-id-token", body["id_token"]!!.jsonPrimitive.content)
        assertEquals("raw-nonce", body["nonce"]!!.jsonPrimitive.content)
        assertEquals("install-1", body["device_id"]!!.jsonPrimitive.content)
        assertEquals("android", body["client_type"]!!.jsonPrimitive.content)
        assertEquals(JsonNull, body["invite_code"])
        assertEquals(JsonNull, body["accepted_terms_version"])

        val signedIn = outcome as ProviderOutcome.SignedIn
        assertEquals("u7", signedIn.tokens.subject)
        assertEquals("a1", store.load()?.accessToken)
        assertEquals("r1", store.load()?.refreshToken)
        assertEquals("sam@example.com", store.load()?.email)
    }

    @Test
    fun `409 signup_required is an answer, not an error, and stores nothing`() = runTest {
        server.enqueue(MockResponse().setResponseCode(409).setBody(signupRequired))
        val outcome = auth().signInWithProvider("google", "google-id-token", "raw-nonce", "install-1")
        val required = outcome as ProviderOutcome.SignUpRequired
        assertEquals("sam@example.com", required.email)
        assertEquals("Enter your invite code to create an account.", required.message)
        assertNull(store.load())
    }

    @Test
    fun `409 signup_required without an email still asks for the invite code`() = runTest {
        server.enqueue(MockResponse().setResponseCode(409).setBody(
            """{"detail":{"code":"signup_required","message":"Sign up first.","email":null}}"""))
        val required = auth().signInWithProvider("google", "t", "n", "d") as ProviderOutcome.SignUpRequired
        assertNull(required.email)
        assertEquals("Sign up first.", required.message)
    }

    @Test
    fun `the same Google token is sent again with the invite code, the terms and the training choice`() = runTest {
        server.enqueue(MockResponse().setBody(tokens))
        auth().signInWithProvider("google", "google-id-token", "raw-nonce", "install-1",
            ProviderSignUp(" GC-ABCD ", SignUpConsent("t1", "p1", trainingOptIn = true)))
        val body = sent()
        assertEquals("google-id-token", body["id_token"]!!.jsonPrimitive.content)
        assertEquals("raw-nonce", body["nonce"]!!.jsonPrimitive.content)
        assertEquals("GC-ABCD", body["invite_code"]!!.jsonPrimitive.content)
        assertEquals("t1", body["accepted_terms_version"]!!.jsonPrimitive.content)
        assertEquals("p1", body["accepted_privacy_version"]!!.jsonPrimitive.content)
        assertTrue(body["training_opt_in"]!!.jsonPrimitive.boolean)
    }

    @Test
    fun `401 and 403 show the server's detail`() = runTest {
        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"detail":"That sign-in could not be checked. Try again."}"""))
        try {
            auth().signInWithProvider("google", "t", "n", "d"); fail("expected a refusal")
        } catch (refusal: AccountRefused) {
            assertEquals("That sign-in could not be checked. Try again.", refusal.message)
        }
        server.enqueue(MockResponse().setResponseCode(403).setBody("""{"detail":"New accounts are not open yet."}"""))
        try {
            auth().signInWithProvider("google", "t", "n", "d"); fail("expected a refusal")
        } catch (refusal: AccountRefused) {
            assertEquals("New accounts are not open yet.", refusal.message)
        }
        assertNull(store.load())
    }

    @Test
    fun `a refusal without the server's words gets a plain message`() = runTest {
        server.enqueue(MockResponse().setResponseCode(502).setBody("<html>bad gateway</html>"))
        try {
            auth().signInWithProvider("google", "t", "n", "d"); fail("expected a refusal")
        } catch (refusal: AccountRefused) {
            assertTrue(refusal.message!!.isNotBlank())
            assertFalse(refusal.message!!.contains("html"))
        }
    }

    // --- The hand-off: POST /api/auth/provider/redeem ---

    @Test
    fun `redeem sends the code, the verifier, the device and android, and stores the tokens`() = runTest {
        server.enqueue(MockResponse().setBody(tokens))
        val outcome = auth().redeemHandoff(code = "one-time-1", verifier = "the-verifier", deviceId = "install-1")
        val request = server.takeRequest()
        assertEquals("/api/auth/provider/redeem", request.path)
        val body = Json.parseToJsonElement(request.body.readUtf8()).jsonObject
        assertEquals("one-time-1", body["code"]!!.jsonPrimitive.content)
        assertEquals("the-verifier", body["verifier"]!!.jsonPrimitive.content)
        assertEquals("install-1", body["device_id"]!!.jsonPrimitive.content)
        assertEquals("android", body["client_type"]!!.jsonPrimitive.content)
        assertEquals(JsonNull, body["invite_code"])
        assertEquals("u7", (outcome as ProviderOutcome.SignedIn).tokens.subject)
        assertEquals("a1", store.load()?.accessToken)
    }

    @Test
    fun `redeem's 409 asks for sign-up, and the same code and verifier go again with it`() = runTest {
        server.enqueue(MockResponse().setResponseCode(409).setBody(signupRequired))
        server.enqueue(MockResponse().setBody(tokens))
        val first = auth().redeemHandoff("one-time-1", "the-verifier", "install-1")
        assertTrue(first is ProviderOutcome.SignUpRequired)
        sent()
        auth().redeemHandoff("one-time-1", "the-verifier", "install-1",
            ProviderSignUp("GC-1", SignUpConsent("t1", "p1", trainingOptIn = false)))
        val again = sent()
        assertEquals("one-time-1", again["code"]!!.jsonPrimitive.content)
        assertEquals("the-verifier", again["verifier"]!!.jsonPrimitive.content)
        assertEquals("GC-1", again["invite_code"]!!.jsonPrimitive.content)
        assertFalse(again["training_opt_in"]!!.jsonPrimitive.boolean)
        assertEquals("a1", store.load()?.accessToken)
    }

    @Test
    fun `redeem's 401 shows the server's detail`() = runTest {
        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"detail":"That sign-in could not be checked. Try again."}"""))
        try {
            auth().redeemHandoff("used", "v", "d"); fail("expected a refusal")
        } catch (refusal: AccountRefused) {
            assertEquals("That sign-in could not be checked. Try again.", refusal.message)
        }
    }
}
