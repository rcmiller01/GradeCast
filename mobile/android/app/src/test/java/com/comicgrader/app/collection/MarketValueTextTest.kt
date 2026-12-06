package com.comicgrader.app.collection

import com.comicgrader.app.collection.sync.MarketMatch
import com.comicgrader.app.collection.sync.MarketPoint
import com.comicgrader.app.collection.sync.MarketValue
import com.comicgrader.app.collection.sync.MarketValueAnswer
import com.comicgrader.app.collection.sync.NoPrice
import java.time.ZoneId
import java.util.TimeZone
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertNull
import org.junit.Test

/**
 * The words on the book page's market value card (Robert, 15 Nov: "now do pricecharting on the phone apps"). They
 * are the web's (impressable-pwa/src/components/MarketValueCard.tsx and MarketValueChart.tsx), word for word where
 * they apply. Written before the card.
 */
class MarketValueTextTest {
    private val matched = MarketMatch(state = "matched", productId = "p1", productName = "Amazing Spider-Man #300", matchedBy = "owner")

    private fun value(
        grade: String = "5.5", lowGrade: String = "5.0", low: Double = 100.5, highGrade: String = "6.0", high: Double = 125.0,
        average: Double = 112.75, floored: Boolean = false, exact: Boolean = false, oneSide: Boolean = false,
    ) = MarketValue(
        grade = grade, lowGrade = lowGrade, low = low, highGrade = highGrade, high = high, average = average,
        floored = floored, exact = exact, oneSide = oneSide, publishedGrades = listOf("2.0", "4.0", "6.0", "8.0"),
        fetchedAt = "2026-11-14T04:00:12+00:00",
    )

    @Test
    fun moneyIsUsDollarsWithCents() {
        assertEquals("$100.50", MarketValueText.money(100.5))
        assertEquals("$1,234.00", MarketValueText.money(1234.0))
        assertEquals("$0.05", MarketValueText.money(0.05))
    }

    @Test
    fun theGradeBelowAndAboveThenTheirAverageIsTheValue() {
        assertEquals(
            listOf("At 5.0 (below)" to "$100.50", "At 6.0 (above)" to "$125.00", "Average, your value" to "$112.75"),
            MarketValueText.lines(value()),
        )
    }

    @Test
    fun anExactGradeIsOneLineAndYourValue() {
        assertEquals(
            listOf("At 6.0" to "$125.00", "Your value" to "$125.00"),
            MarketValueText.lines(value(grade = "6.0", lowGrade = "6.0", low = 125.0, highGrade = "6.0", average = 125.0, exact = true)),
        )
    }

    @Test
    fun oneGradeOnBothSidesIsYourValueNotAnAverage() {
        val lines = MarketValueText.lines(value(lowGrade = "6.0", low = 125.0, highGrade = "6.0", average = 125.0))
        assertEquals("Your value" to "$125.00", lines.last())
    }

    @Test
    fun aFlooredValueHasOnlyTheFloorAndSaysWhy() {
        val floored = value(grade = "0.5", lowGrade = "2.0", low = 30.0, highGrade = "2.0", high = 30.0, average = 30.0, floored = true)
        assertEquals(listOf("At 2.0" to "$30.00", "Your value" to "$30.00"), MarketValueText.lines(floored))
        assertEquals(
            "Your grade is 0.5. PriceCharting's lowest graded price is at 2.0, so the price is set at 2.0.",
            MarketValueText.notes(floored).first(),
        )
    }

    @Test
    fun oneSideSaysOnlyTheLowerPriceIsUsed() {
        val notes = MarketValueText.notes(value(oneSide = true))
        assertEquals(
            "PriceCharting has no price within 1 point on the other side of your 5.5, so only the 5.0 price is used.",
            notes.first(),
        )
    }

    @Test
    fun theLadderNoteNamesThePublishedGrades() {
        assertEquals(
            listOf(
                "PriceCharting publishes prices at 2.0, 4.0, 6.0, 8.0 for this comic. Their 4.0, 6.0 and 8.0 prices also " +
                    "cover 4.5, 6.5 and 8.5. Your locked grade is 5.5; the value is the average of the published grade below and above it.",
            ),
            MarketValueText.notes(value()),
        )
    }

    @Test
    fun noPriceAndNoValueSayWhy() {
        assertEquals(
            "No price listed: PriceCharting's nearest graded price is at 2.0, more than 1 point from your 0.5.",
            MarketValueText.noValue(MarketValueAnswer(match = matched, noPrice = NoPrice(grade = "0.5", nearestGrade = "2.0"))),
        )
        assertEquals(
            "No value yet: this comic has no locked grade, or PriceCharting has no graded prices for it.",
            MarketValueText.noValue(MarketValueAnswer(match = matched)),
        )
        assertNull(MarketValueText.noValue(MarketValueAnswer(match = matched, value = value())))
    }

    @Test
    fun theMatchLineNamesTheComicAndTheDayOfThePrices() {
        val utc = ZoneId.of("UTC")
        assertEquals(
            "Matched to Amazing Spider-Man #300 · prices from Nov 14, 2026",
            MarketValueText.matchedLine(MarketValueAnswer(match = matched, value = value()), utc),
        )
        assertEquals(
            "Matched to Amazing Spider-Man #300 (the only exact match)",
            MarketValueText.matchedLine(MarketValueAnswer(match = matched.copy(matchedBy = "auto")), utc),
        )
        assertNull(MarketValueText.matchedLine(MarketValueAnswer(match = MarketMatch(state = "candidates")), utc))
    }

    @Test
    fun theFetchDayIsTheOwnersLocalDay() {
        // 04:00 UTC on the 14th is still the 13th in Los Angeles.
        assertEquals("Nov 13, 2026", MarketValueText.fetchedOn("2026-11-14T04:00:12+00:00", ZoneId.of("America/Los_Angeles")))
        assertEquals("Nov 14, 2026", MarketValueText.fetchedOn("2026-11-14T04:00:12+00:00", ZoneId.of("UTC")))
        assertNull(MarketValueText.fetchedOn("not a date", ZoneId.of("UTC")))
    }

    @Test
    fun anUnmatchedComicIsPickedOnTheWeb() {
        assertEquals("Pick which PriceCharting comic this is on the web.", MarketValueText.PICK_ON_THE_WEB)
    }

    @Test
    fun aHistoryDayIsTheCalendarDayWhateverTheTimeZone() {
        val saved = TimeZone.getDefault()
        try {
            for (zone in listOf("Pacific/Kiritimati", "Pacific/Pago_Pago", "UTC")) {
                TimeZone.setDefault(TimeZone.getTimeZone(zone))
                assertEquals("Nov 14, 2026", MarketValueText.day("2026-11-14"))
            }
        } finally {
            TimeZone.setDefault(saved)
        }
    }

    @Test
    fun noHistoryDrawsNothingAndOneDaySaysWhenTheChartStarts() {
        assertNull(MarketValueText.chart(emptyList()))
        val first = assertIs<MarketChart.FirstDay>(MarketValueText.chart(listOf(MarketPoint("2026-11-14", 112.75))))
        assertEquals("The chart starts with a second day of prices. Prices are read every morning.", first.note)
    }

    @Test
    fun aRisingLineIsDescribedInWords() {
        val chart = assertIs<MarketChart.Line>(
            MarketValueText.chart(
                listOf(MarketPoint("2026-11-14", 36.95), MarketPoint("2026-11-15", 35.5), MarketPoint("2026-11-16", 40.0)),
            ),
        )
        assertEquals("Your value from Nov 14, 2026 ($36.95) to Nov 16, 2026 ($40.00)", chart.description)
        assertEquals("Up $3.05 since Nov 14, 2026", chart.change)
        assertEquals("High $40.00", chart.high)
        assertEquals("Low $35.50", chart.low)
        assertEquals(listOf(36.95, 35.5, 40.0), chart.values)
    }

    @Test
    fun aFallingOrFlatLineSaysSo() {
        val down = assertIs<MarketChart.Line>(MarketValueText.chart(listOf(MarketPoint("2026-11-14", 40.0), MarketPoint("2026-11-15", 36.95))))
        assertEquals("Down $3.05 since Nov 14, 2026", down.change)
        val flat = assertIs<MarketChart.Line>(MarketValueText.chart(listOf(MarketPoint("2026-11-14", 40.0), MarketPoint("2026-11-15", 40.0))))
        assertEquals("No change since Nov 14, 2026", flat.change)
    }

    @Test
    fun aChangeSmallerThanACentIsNoChange() {
        val tiny = assertIs<MarketChart.Line>(MarketValueText.chart(listOf(MarketPoint("2026-11-14", 40.0), MarketPoint("2026-11-15", 40.004))))
        assertEquals("No change since Nov 14, 2026", tiny.change)
    }

    // 15 Nov: with a price on one side only, the node sends that grade as both low and high; it is listed once.
    @Test
    fun aPriceOnOneSideIsListedOnce() {
        val lines = MarketValueText.lines(value(grade = "6.5", lowGrade = "6.0", low = 20.72, highGrade = "6.0", high = 20.72, average = 20.72, oneSide = true))
        assertEquals(listOf("At 6.0" to "$20.72", "Your value" to "$20.72"), lines)
    }
}
