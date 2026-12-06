package com.comicgrader.app.collection

import kotlin.test.assertEquals
import kotlin.test.assertNull
import org.junit.Test

/** The Dashboard's value figure: the node's prices only, with how many comics it covers and how old they are. Written first. */
class PortfolioValueTest {
    private fun book(id: String, fmv: Double? = null, at: String? = null, server: Boolean = true) = CollectionItem(
        id = id, comicId = id, gradeStr = "8.0", provenanceDisplay = "Graded", totalDeduction = 0.0, acceptedAtEpochMs = 1,
        fmvValue = fmv, fmvUpdated = at, fromServer = server,
    )

    @Test
    fun sumsOnlyPricedComicsAndSaysHowManyThatIs() {
        val value = PortfolioValue.of(listOf(book("a", 100.0, "2026-10-01T00:00:00+00:00"), book("b", 50.5, "2026-10-05T00:00:00+00:00"), book("c")))!!
        assertEquals(150.5, value.total)
        assertEquals(2, value.priced)
        assertEquals(3, value.count)
    }

    @Test
    fun theDateIsTheOldestPriceSoStalenessIsNeverUnderstated() {
        val value = PortfolioValue.of(listOf(book("a", 1.0, "2026-10-05T00:00:00+00:00"), book("b", 1.0, "2026-09-20T00:00:00+00:00")))!!
        assertEquals("2026-09-20T00:00:00+00:00", value.oldestPriceAt)
    }

    @Test
    fun noPricedComicsMeansNoTotalButTheCoverageIsStillKnown() {
        val value = PortfolioValue.of(listOf(book("a"), book("b")))!!
        assertEquals(0, value.priced)
        assertEquals(2, value.count)
        assertNull(value.oldestPriceAt)
    }

    @Test
    fun theLocalListHasNoValueFigureAtAll() {
        assertNull(PortfolioValue.of(listOf(book("a", server = false))))
        assertNull(PortfolioValue.of(emptyList()))
    }

    @Test
    fun aZeroPriceCountsAsPricedButNegativeOrNaNIsIgnored() {
        val value = PortfolioValue.of(listOf(book("a", 0.0), book("b", -5.0), book("c", Double.NaN)))!!
        assertEquals(1, value.priced)
        assertEquals(0.0, value.total)
    }

    @Test
    fun coverageWordingIsPlain() {
        val v = PortfolioValue(total = 10.0, priced = 2, count = 3, oldestPriceAt = null)
        assertEquals("2 of 3 comics priced", v.coverageLabel())
        assertEquals("1 of 1 comic priced", PortfolioValue(1.0, 1, 1, null).coverageLabel())
    }

    // 15 Nov: the Dashboard adds up the PriceCharting values the book pages show, when the account sees them.
    @Test
    fun priceChartingValuesReplaceTheOldPricesWhenTheAccountSeesThem() {
        val market = mapOf(
            "a" to com.comicgrader.app.collection.sync.MarketValue(grade = "6.0", lowGrade = "6.0", low = 20.72, highGrade = "6.0", high = 20.72,
                average = 20.72, exact = true, fetchedAt = "2026-11-15T09:00:00+00:00"),
            "b" to com.comicgrader.app.collection.sync.MarketValue(grade = "3.0", lowGrade = "3.0", low = 20.0, highGrade = "3.0", high = 20.0,
                average = 20.0, exact = true, fetchedAt = "2026-11-14T09:00:00+00:00"),
        )
        val value = PortfolioValue.of(listOf(book("a", 999.0, "2026-10-01T00:00:00+00:00"), book("b"), book("c")), market)!!
        assertEquals(40.72, value.total, 0.001)
        assertEquals(2, value.priced)
        assertEquals(3, value.count)
        assertEquals("2026-11-14T09:00:00+00:00", value.oldestPriceAt)
    }

    // 15 Nov: the Dashboard showed "Prices as of Nov 15" for a price read at 22:08 on Nov 14 in New York (UTC's day);
    // the book page said Nov 14. The date is the owner's own day, as on the book page.
    @Test
    fun theOldestPriceDateIsTheOwnersOwnDay() {
        val value = PortfolioValue.of(listOf(book("a", 20.0, "2026-11-15T03:08:31+00:00")))!!
        assertEquals("Prices as of Nov 14, 2026", value.pricesAsOf(java.time.ZoneId.of("America/New_York")))
        assertEquals("Prices as of Nov 15, 2026", value.pricesAsOf(java.time.ZoneId.of("UTC")))
        assertNull(PortfolioValue.of(listOf(book("b")))!!.pricesAsOf(java.time.ZoneId.of("UTC")))
    }
}
