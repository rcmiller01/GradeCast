package com.comicgrader.app.collection

import com.comicgrader.app.collection.sync.MarketPoint
import com.comicgrader.app.collection.sync.MarketValue
import com.comicgrader.app.collection.sync.MarketValueAnswer
import java.text.NumberFormat
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/** The value chart's words: nothing, a note on the first day, or the line and what it says. */
sealed interface MarketChart {
    data class FirstDay(val note: String) : MarketChart

    data class Line(
        val values: List<Double>,
        /** Said for anyone who cannot see the line. */
        val description: String,
        val change: String,
        val high: String,
        val low: String,
    ) : MarketChart
}

/**
 * The words on the market value card, the web's word for word (impressable-pwa/src/components/MarketValueCard.tsx
 * and MarketValueChart.tsx). Pure, so they are checked on the JVM.
 */
object MarketValueText {
    const val PICK_ON_THE_WEB = "Pick which PriceCharting comic this is on the web."
    const val FIRST_DAY = "The chart starts with a second day of prices. Prices are read every morning."

    private val DAY = DateTimeFormatter.ofPattern("MMM d, yyyy", Locale.US)

    fun money(value: Double): String = NumberFormat.getCurrencyInstance(Locale.US).format(value)

    /** A history day, "YYYY-MM-DD", as the calendar day it names: never shifted by a time zone. */
    fun day(date: String): String = runCatching { LocalDate.parse(date).format(DAY) }.getOrDefault(date)

    /** When PriceCharting's prices were read, as the owner's own day. */
    fun fetchedOn(iso: String, zone: ZoneId = ZoneId.systemDefault()): String? =
        runCatching { OffsetDateTime.parse(iso).atZoneSameInstant(zone).toLocalDate().format(DAY) }.getOrNull()

    /** Label and amount, as the web's list. */
    fun lines(value: MarketValue): List<Pair<String, String>> = buildList {
        // A price on one side only comes with the same grade low and high: listed once (15 Nov).
        if (value.exact || value.lowGrade == value.highGrade) {
            add("At ${value.lowGrade}" to money(value.low))
        } else {
            add("At ${value.lowGrade}${if (value.floored) "" else " (below)"}" to money(value.low))
            if (!value.floored) add("At ${value.highGrade} (above)" to money(value.high))
        }
        add((if (value.lowGrade == value.highGrade) "Your value" else "Average, your value") to money(value.average))
    }

    fun notes(value: MarketValue): List<String> = buildList {
        if (value.floored) {
            add("Your grade is ${value.grade}. PriceCharting's lowest graded price is at ${value.lowGrade}, so the price is set at ${value.lowGrade}.")
        }
        if (value.oneSide) {
            add("PriceCharting has no price within 1 point on the other side of your ${value.grade}, so only the ${value.lowGrade} price is used.")
        }
        add(
            "PriceCharting publishes prices at ${value.publishedGrades.joinToString(", ")} for this comic. Their 4.0, 6.0 and 8.0 prices also " +
                "cover 4.5, 6.5 and 8.5. Your locked grade is ${value.grade}; the value is the average of the published grade below and above it.",
        )
    }

    /** Why a matched comic has no value; null when it has one. */
    fun noValue(answer: MarketValueAnswer): String? {
        if (answer.value != null) return null
        val none = answer.noPrice
            ?: return "No value yet: this comic has no locked grade, or PriceCharting has no graded prices for it."
        return "No price listed: PriceCharting's nearest graded price is at ${none.nearestGrade}, more than 1 point from your ${none.grade}."
    }

    /** "Matched to <comic> · prices from <day>"; null unless the comic is matched. */
    fun matchedLine(answer: MarketValueAnswer, zone: ZoneId = ZoneId.systemDefault()): String? {
        val match = answer.match
        if (!match.matched) return null
        val auto = if (match.matchedBy == "auto") " (the only exact match)" else ""
        val from = answer.value?.fetchedAt?.let { fetchedOn(it, zone) }?.let { " · prices from $it" }.orEmpty()
        return "Matched to ${match.productName.orEmpty()}$auto$from"
    }

    fun chart(history: List<MarketPoint>): MarketChart? {
        if (history.isEmpty()) return null
        if (history.size == 1) return MarketChart.FirstDay(FIRST_DAY)
        val first = history.first()
        val last = history.last()
        val values = history.map { it.average }
        val change = Math.round((last.average - first.average) * 100) / 100.0
        val since = day(first.date)
        val changeText = when {
            change > 0 -> "Up ${money(change)} since $since"
            change < 0 -> "Down ${money(-change)} since $since"
            else -> "No change since $since"
        }
        return MarketChart.Line(
            values = values,
            description = "Your value from $since (${money(first.average)}) to ${day(last.date)} (${money(last.average)})",
            change = changeText,
            high = "High ${money(values.max())}",
            low = "Low ${money(values.min())}",
        )
    }
}
