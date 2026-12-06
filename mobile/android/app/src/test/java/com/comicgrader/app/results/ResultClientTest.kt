package com.comicgrader.app.results

import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

/**
 * The phone reads a comic's result and the account's past comics from the routes the web uses (alpha plan
 * M4.2, gaps G2, G12 and G15): GET /capture-submissions/{id}/result, locked once with POST when the audit
 * is complete, and History from GET /capture-submissions/audit-queue?state=all&order=newest. Before the
 * audit there is no grade anywhere (decisions 14 and 16).
 */
class ResultClientTest {
    private lateinit var server: MockWebServer

    @Before
    fun setUp() { server = MockWebServer(); server.start() }

    @After
    fun tearDown() = server.shutdown()

    private fun client() = ResultClient(server.url("/").toString(), OkHttpClient())

    @Test
    fun `history lists every comic of the account, newest first, a page at a time`() = runTest {
        server.enqueue(MockResponse().setBody("""{"items":[
            {"submission_id":"s2","job_id":"j2","state":"completed","title":"X-Men #241","created_at":"2026-11-12T20:01:00Z","grade":"9.2","reviewed":8,"total":8},
            {"submission_id":"s1","job_id":"j1","state":"in_review","title":null,"created_at":"2026-11-10T09:00:00Z","grade":null,"reviewed":3,"total":8}],
            "counts":{"completed":1,"in_review":1},"next_cursor":"abc"}"""))
        server.enqueue(MockResponse().setBody("""{"items":[],"counts":{},"next_cursor":null}"""))
        val first = client().history()
        assertEquals(listOf("s2", "s1"), first.items.map { it.submissionId })
        assertEquals("9.2", first.items[0].grade)
        assertNull(first.items[1].grade)
        assertEquals(3, first.items[1].reviewed)
        assertEquals("abc", first.nextCursor)
        client().history(cursor = "abc")
        assertEquals("/capture-submissions/audit-queue?state=all&order=newest&limit=30", server.takeRequest().path)
        assertEquals("/capture-submissions/audit-queue?state=all&order=newest&limit=30&cursor=abc", server.takeRequest().path)
    }

    @Test
    fun `a completed audit is locked once, then shown`() = runTest {
        server.enqueue(MockResponse().setBody("""{"submission_id":"s1","job_id":"j1","state":"needs_lock","title":"X-Men #241"}"""))
        server.enqueue(MockResponse().setBody("""{"submission_id":"s1","job_id":"j1","state":"ready","title":"X-Men #241",
            "grade":"9.2","locked_at":"2026-11-12T20:30:00Z",
            "counts":{"kept":3,"rejected":1,"added":1,"severity_changed":1,"type_changed":0,"noted":0},
            "defects":[{"id":"c1","view":"front_flat","type":"corner_wear","label":"Top right corner wear","status":"kept",
              "severity":"Major","ai_severity":"Moderate","ai_type":null,"rejected_because":null,"note":null}],
            "check_by_eye":["stains"],"not_checked":["restoration"],"disclaimer":"Decision support, not a certified grade."}"""))
        val result = client().resultFor("s1")
        assertEquals(ResultState.READY, result.state)
        assertEquals("9.2", result.grade)
        assertEquals("Major", result.defects.single().severity)
        assertEquals("GET", server.takeRequest().method)
        val lock = server.takeRequest()
        assertEquals("POST", lock.method)
        assertEquals("/capture-submissions/s1/result", lock.path)
    }

    @Test
    fun `a lost sign-in is said as such, not as a lost connection`() {
        assertEquals("Your sign-in has ended. Sign in again.",
            ResultClient.words(com.comicgrader.app.auth.AuthenticationRequiredException(), "Check the connection."))
    }

    @Test
    fun `before the audit the result has no grade and nothing is locked`() = runTest {
        server.enqueue(MockResponse().setBody("""{"submission_id":"s1","job_id":"j1","state":"needs_audit","reviewed":2,"total":9,
            "identity":{"name":"X-Men #241","source":"cover"},
            "cost":{"paid_by":"you","cost_usd":1.37,"cost_complete":true,"calls":42,
              "models":[{"model":"google/gemini-3.8-flash","providers":["Google"],"calls":40,"cost_usd":1.2}]}}"""))
        val result = client().resultFor("s1")
        assertEquals(ResultState.NEEDS_AUDIT, result.state)
        assertNull(result.grade)
        assertEquals("X-Men #241", result.identity?.name)
        assertEquals(1.37, result.cost?.costUsd)
        assertEquals(1, server.requestCount)
    }
}
