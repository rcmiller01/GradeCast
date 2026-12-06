package com.comicgrader.app.auth

import com.comicgrader.app.results.ResultClient
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.io.IOException
import java.util.concurrent.atomic.AtomicReference

/**
 * Found installing the M4 beta on Robert's Pixel, 13 Nov: the stored sign-in was gone (a refresh the server
 * turned down clears it), and the first History call killed the app. The bearer identity throws when there is
 * no token; inside an asynchronous OkHttp call (every suspend Retrofit call) anything but an IOException is
 * rethrown on OkHttp's own thread, which ends the process. With no sign-in a call must fail like any failed
 * call, which every caller already handles.
 */
class SignedOutCallTest {
    private lateinit var server: MockWebServer
    private val uncaught = AtomicReference<Throwable?>(null)
    private var previous: Thread.UncaughtExceptionHandler? = null

    @Before
    fun setUp() {
        server = MockWebServer(); server.start()
        previous = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { _, error -> uncaught.set(error) }
    }

    @After
    fun tearDown() {
        Thread.setDefaultUncaughtExceptionHandler(previous)
        server.shutdown()
    }

    @Test
    fun `a call made with no sign-in fails as a call and does not kill the app`() {
        val client = OkHttpClient.Builder()
            .addInterceptor(AuthHeaderInterceptor(BearerIdentityProvider(InMemoryAuthTokenStore())))
            .build()
        try {
            runBlocking { ResultClient(server.url("/").toString(), client).history() }
            fail("expected the call to fail")
        } catch (failed: IOException) {
            // as for a lost connection: the screen says it could not load, and offers Try again
        }
        Thread.sleep(300)                                   // let OkHttp's thread finish
        assertNull("nothing may escape onto OkHttp's thread", uncaught.get())
        assertEquals(0, server.requestCount)               // nothing is sent without a sign-in
    }
}
