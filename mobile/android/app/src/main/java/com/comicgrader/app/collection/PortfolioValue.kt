package com.comicgrader.app.collection

/**
 * The Dashboard's value figure. Only the node's prices are added up (nothing is estimated on the phone), and it always
 * says how many comics the figure covers and how old the oldest price is, so a partial total is never presented as the whole.
 * Null for the old local list, which has no prices.
 */
data class PortfolioValue(
    val total: Double,
    val priced: Int,
    val count: Int,
    /** ISO timestamp of the oldest price included; null when nothing is priced. */
    val oldestPriceAt: String?,
) {
    fun coverageLabel(): String = "$priced of $count ${if (count == 1) "comic" else "comics"} priced"

    /** "Prices as of Nov 14, 2026": the oldest price's day in the owner's time zone, as the book page says it. */
    fun pricesAsOf(zone: java.time.ZoneId = java.time.ZoneId.systemDefault()): String? =
        oldestPriceAt?.let { MarketValueText.fetchedOn(it, zone) }?.let { "Prices as of $it" }

    companion object {
        /**
         * [market] is the PriceCharting values the book pages show (15 Nov), by comic id; when the account sees them they
         * replace the old collection-row prices, which are off for the alpha.
         */
        fun of(items: List<CollectionItem>, market: Map<String, com.comicgrader.app.collection.sync.MarketValue>? = null): PortfolioValue? {
            val served = items.filter { it.fromServer }
            if (served.isEmpty()) return null
            if (market != null) {
                val priced = served.mapNotNull { item -> market[item.id]?.takeIf { !it.average.isNaN() && it.average >= 0.0 } }
                return PortfolioValue(
                    total = priced.sumOf { it.average },
                    priced = priced.size,
                    count = served.size,
                    oldestPriceAt = priced.mapNotNull { it.fetchedAt }.minOrNull(),
                )
            }
            val priced = served.filter { it.fmvValue != null && !it.fmvValue.isNaN() && it.fmvValue >= 0.0 }
            return PortfolioValue(
                total = priced.sumOf { it.fmvValue!! },
                priced = priced.size,
                count = served.size,
                // ISO timestamps with the same offset compare correctly as strings; the node serves them in UTC.
                oldestPriceAt = priced.mapNotNull { it.fmvUpdated }.minOrNull(),
            )
        }
    }
}
