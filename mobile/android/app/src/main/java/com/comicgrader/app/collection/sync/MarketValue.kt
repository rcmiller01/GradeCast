package com.comicgrader.app.collection.sync

import com.comicgrader.app.network.comicGraderJson
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import retrofit2.HttpException
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path

/**
 * A comic's market value from PriceCharting (Robert, 15 Nov: "now do pricecharting on the phone apps"). The same two
 * routes the web's card uses (impressable-pwa/src/api/marketValueApi.ts); picking which PriceCharting comic is the
 * owner's stays on the web. [itemId] is the node's collection id. See mobile/wire_contract_v1.md, "Market values".
 */
interface MarketValueApi {
    /** 404 when this account does not see values, or the comic is not found. */
    @GET("api/collection/{item_id}/market-value")
    suspend fun get(@Path("item_id") itemId: String): MarketValueAnswer

    /** Today's prices for the matched comic. 409 before the pick, 502 when PriceCharting does not answer. */
    @POST("api/collection/{item_id}/market-value/refresh")
    suspend fun refresh(@Path("item_id") itemId: String, @Body body: RefreshPrices = RefreshPrices()): MarketValueAnswer

    /** Every matched comic's value at once, by comic id, for the Dashboard (15 Nov). 404 when this account does not see values. */
    @GET("api/collection/market-values")
    suspend fun list(): MarketValueList
}

@Serializable
data class MarketValueList(val values: Map<String, MarketValue> = emptyMap())

/** The refresh takes an empty JSON object. */
@Serializable
class RefreshPrices

@Serializable
data class MarketValueAnswer(
    val source: String = "pricecharting",
    val match: MarketMatch,
    val value: MarketValue? = null,
    @SerialName("no_price") val noPrice: NoPrice? = null,
    /** One point a day, oldest first. Absent or null from an older node: no points. */
    val history: List<MarketPoint>? = null,
) {
    val points: List<MarketPoint> get() = history.orEmpty()
}

/** Which PriceCharting comic this is: "unmatched", "candidates", "matched" or "no_match". */
@Serializable
data class MarketMatch(
    val state: String,
    @SerialName("product_id") val productId: String? = null,
    @SerialName("product_name") val productName: String? = null,
    @SerialName("product_image") val productImage: String? = null,
    /** "owner" or "auto" (the only exact match). */
    @SerialName("matched_by") val matchedBy: String? = null,
) {
    val matched: Boolean get() = state == "matched"
}

@Serializable
data class MarketValue(
    val grade: String,
    @SerialName("low_grade") val lowGrade: String,
    val low: Double,
    @SerialName("high_grade") val highGrade: String,
    val high: Double,
    val average: Double,
    val floored: Boolean = false,
    val exact: Boolean = false,
    @SerialName("one_side") val oneSide: Boolean = false,
    @SerialName("published_grades") val publishedGrades: List<String> = emptyList(),
    @SerialName("fetched_at") val fetchedAt: String? = null,
)

@Serializable
data class NoPrice(
    val grade: String,
    @SerialName("nearest_grade") val nearestGrade: String,
)

@Serializable
data class MarketPoint(val date: String, val average: Double)

sealed interface MarketValueResult {
    data class Shown(val answer: MarketValueAnswer) : MarketValueResult

    /** This account does not see values, or the value could not be read: no card at all, as on the web. */
    data object Hidden : MarketValueResult

    /** One sentence for the card; what it showed before stays. */
    data class Failed(val message: String) : MarketValueResult
}

class MarketValueRepository(private val api: MarketValueApi) {
    suspend fun load(itemId: String): MarketValueResult = try {
        MarketValueResult.Shown(api.get(itemId))
    } catch (e: CancellationException) {
        throw e
    } catch (_: Exception) {
        // A 404 means this account does not see values. Anything else also shows no card, as the web's card does.
        MarketValueResult.Hidden
    }

    suspend fun refresh(itemId: String): MarketValueResult = try {
        MarketValueResult.Shown(api.refresh(itemId))
    } catch (e: CancellationException) {
        throw e
    } catch (e: HttpException) {
        MarketValueResult.Failed(detailOf(e) ?: "Today's prices could not be fetched (HTTP ${e.code()}). Try again.")
    } catch (_: IOException) {
        MarketValueResult.Failed("PriceCharting could not be reached. Check your connection.")
    } catch (_: Exception) {
        MarketValueResult.Failed("PriceCharting's answer could not be read. Try again.")
    }

    /** Every matched comic's value by comic id, or null when this account does not see values or they cannot be read. */
    suspend fun values(): Map<String, MarketValue>? = try {
        api.list().values
    } catch (e: CancellationException) {
        throw e
    } catch (_: Exception) {
        null
    }

    private fun detailOf(e: HttpException): String? = runCatching {
        val raw = e.response()?.errorBody()?.string().orEmpty()
        ((comicGraderJson.parseToJsonElement(raw) as JsonObject)["detail"] as? JsonPrimitive)
            ?.takeIf { it.isString }?.content?.takeIf { it.isNotBlank() }
    }.getOrNull()
}
