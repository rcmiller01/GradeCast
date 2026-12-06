package com.comicgrader.app.collection.sync

import com.comicgrader.app.network.comicGraderJson
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Before
import org.junit.Test
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory

/**
 * A comic's PriceCharting value on the phone (Robert, 15 Nov: "now do pricecharting on the phone apps"): the same two
 * routes the web uses, GET and refresh of api/collection/{item_id}/market-value. A 404 on reading means this account
 * does not see values, and the page then shows no card at all. Written before the client.
 */
class MarketValueRepositoryTest {
    private lateinit var server: MockWebServer
    private lateinit var repository: MarketValueRepository

    @Before
    fun start() {
        server = MockWebServer().also { it.start() }
        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .client(OkHttpClient())
            .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType()))
            .build()
            .create(MarketValueApi::class.java)
        repository = MarketValueRepository(api)
    }

    @After
    fun stop() {
        runCatching { server.shutdown() }
    }

    private fun answer(code: Int = 200, body: String = SAMPLE) =
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body))

    @Test
    fun theNodesAnswerIsReadIgnoringKeysThePhoneDoesNotUse() {
        val read = comicGraderJson.decodeFromString(MarketValueAnswer.serializer(), SAMPLE)
        assertEquals("matched", read.match.state)
        assertTrue(read.match.matched)
        assertEquals("Amazing Spider-Man #300", read.match.productName)
        assertEquals("owner", read.match.matchedBy)
        val value = read.value!!
        assertEquals("5.5", value.grade)
        assertEquals("5.0", value.lowGrade)
        assertEquals(100.5, value.low)
        assertEquals("6.0", value.highGrade)
        assertEquals(125.0, value.high)
        assertEquals(112.75, value.average)
        assertEquals(listOf("2.0", "4.0", "6.0"), value.publishedGrades)
        assertEquals("2026-11-14T04:00:12+00:00", value.fetchedAt)
        assertNull(read.noPrice)
        assertEquals(listOf(MarketPoint("2026-11-14", 112.75), MarketPoint("2026-11-15", 115.0)), read.points)
    }

    @Test
    fun anAnswerWithoutHistoryHasNoPoints() {
        val read = comicGraderJson.decodeFromString(
            MarketValueAnswer.serializer(),
            """{"source":"pricecharting","match":{"state":"unmatched","product_id":null,"product_name":null,
               "product_image":null,"matched_by":null,"query":"Hulk 181","candidates":[]},"value":null,"no_price":null}""",
        )
        assertEquals(emptyList(), read.points)
        assertEquals("unmatched", read.match.state)
        assertNull(read.value)
        val nullHistory = comicGraderJson.decodeFromString(
            MarketValueAnswer.serializer(),
            """{"match":{"state":"matched"},"value":null,"no_price":{"grade":"0.5","nearest_grade":"2.0"},"history":null}""",
        )
        assertEquals(emptyList(), nullHistory.points)
        assertEquals("2.0", nullHistory.noPrice!!.nearestGrade)
    }

    @Test
    fun theValueIsReadFromTheComicsOwnRoute() = runBlocking<Unit> {
        answer()
        val shown = assertIs<MarketValueResult.Shown>(repository.load("item-42"))
        assertEquals(112.75, shown.answer.value!!.average)
        val request = server.takeRequest()
        assertEquals("GET", request.method)
        assertEquals("/api/collection/item-42/market-value", request.path)
    }

    @Test
    fun anAccountThatMayNotSeeValuesGetsNoCard() = runBlocking<Unit> {
        answer(404, """{"detail":"Not found"}""")
        assertIs<MarketValueResult.Hidden>(repository.load("item-42"))
    }

    @Test
    fun aValueThatCannotBeReadShowsNoCardLikeTheWeb() = runBlocking<Unit> {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        assertIs<MarketValueResult.Hidden>(repository.load("item-42"))
    }

    @Test
    fun todaysPricesAreAskedForWithAnEmptyBody() = runBlocking<Unit> {
        answer()
        assertIs<MarketValueResult.Shown>(repository.refresh("item-42"))
        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/api/collection/item-42/market-value/refresh", request.path)
        assertEquals("{}", request.body.readUtf8())
    }

    @Test
    fun aRefreshBeforeThePickSaysWhatTheServerSaid() = runBlocking<Unit> {
        answer(409, """{"detail":"Pick the PriceCharting comic first."}""")
        assertEquals("Pick the PriceCharting comic first.", assertIs<MarketValueResult.Failed>(repository.refresh("item-42")).message)
    }

    @Test
    fun aRefreshPriceChartingCouldNotAnswerSaysWhatTheServerSaid() = runBlocking<Unit> {
        answer(502, """{"detail":"PriceCharting could not be reached. Try again in a minute."}""")
        assertEquals(
            "PriceCharting could not be reached. Try again in a minute.",
            assertIs<MarketValueResult.Failed>(repository.refresh("item-42")).message,
        )
    }

    @Test
    fun aRefreshWithoutAConnectionSaysToCheckIt() = runBlocking<Unit> {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        assertEquals(
            "PriceCharting could not be reached. Check your connection.",
            assertIs<MarketValueResult.Failed>(repository.refresh("item-42")).message,
        )
    }

    @Test
    fun aRefreshFailureWithoutADetailStillSaysSomething() = runBlocking<Unit> {
        answer(500, "oops")
        assertEquals(
            "Today's prices could not be fetched (HTTP 500). Try again.",
            assertIs<MarketValueResult.Failed>(repository.refresh("item-42")).message,
        )
    }

    // 15 Nov: the Dashboard reads every matched comic's value at once (GET api/collection/market-values, as the web's list).
    @Test
    fun everyValueIsReadAtOnceAndAnAccountThatDoesNotSeeValuesGetsNone() = runBlocking<Unit> {
        answer(body = """{"source":"pricecharting","values":{"c1":{"source":"pricecharting","product_id":"1","grade":"3.0","low_grade":"3.0","low":20.0,"high_grade":"3.0","high":20.0,"average":20.0,"floored":false,"exact":true,"one_side":false,"ungraded":21.85,"published_grades":["2.0","3.0"],"fetched_at":"2026-11-14T09:00:00+00:00"}},"no_price":{"c2":{"grade":"0.5","nearest_grade":"2.0"}}}""")
        val values = repository.values()!!
        assertEquals(setOf("c1"), values.keys)
        assertEquals(20.0, values.getValue("c1").average)
        assertEquals("/api/collection/market-values", server.takeRequest().path)
        answer(code = 404, body = """{"detail":"Not found"}""")
        assertNull(repository.values())
    }

    companion object {
        val SAMPLE = """
            {"source":"pricecharting",
             "match":{"state":"matched","product_id":"p1","product_name":"Amazing Spider-Man #300",
                      "product_image":"https://example.test/c.jpg","matched_by":"owner","query":"Amazing Spider-Man 300",
                      "candidates":[],"searched_at":null},
             "value":{"grade":"5.5","low_grade":"5.0","low":100.5,"high_grade":"6.0","high":125.0,"average":112.75,
                      "floored":false,"exact":false,"one_side":false,"published_grades":["2.0","4.0","6.0"],
                      "fetched_at":"2026-11-14T04:00:12+00:00","something_new":1},
             "no_price":null,
             "history":[{"date":"2026-11-14","average":112.75},{"date":"2026-11-15","average":115.0}],
             "named":null}
        """.trimIndent()
    }
}
