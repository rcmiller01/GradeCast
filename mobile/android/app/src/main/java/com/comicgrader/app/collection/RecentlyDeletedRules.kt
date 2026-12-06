package com.comicgrader.app.collection

import java.time.Instant
import java.time.ZoneId

/**
 * The 30-day Recently deleted rules. Mirrors the web app and the node
 * (impressable-pwa/src/utils/recentlyDeleted.ts, impressable-node recently_deleted.py).
 * This is display arithmetic on a delete time, not grading.
 */
object RecentlyDeletedRules {
    const val RETENTION_DAYS = 30
    const val EXPIRING_SOON_DAYS = 3
    private const val DAY_MS = 24L * 60 * 60 * 1000

    fun expiresAt(deletedAtEpochMs: Long): Long = deletedAtEpochMs + RETENTION_DAYS * DAY_MS

    /** Calendar days from today to the expiry date in [zone], never below 0. 0 means "Expires today". */
    fun daysLeft(
        deletedAtEpochMs: Long,
        nowEpochMs: Long,
        zone: ZoneId = ZoneId.systemDefault(),
    ): Int {
        val expiryDay = Instant.ofEpochMilli(expiresAt(deletedAtEpochMs)).atZone(zone).toLocalDate()
        val today = Instant.ofEpochMilli(nowEpochMs).atZone(zone).toLocalDate()
        return maxOf(0L, expiryDay.toEpochDay() - today.toEpochDay()).toInt()
    }

    fun isExpiringSoon(daysLeft: Int): Boolean = daysLeft <= EXPIRING_SOON_DAYS

    /** Words, never colour alone: the warning colour is added on top of this text. */
    fun expiryLabel(daysLeft: Int): String = when {
        daysLeft <= 0 -> "Expires today"
        daysLeft == 1 -> "Expires tomorrow"
        daysLeft <= EXPIRING_SOON_DAYS -> "Expires in $daysLeft days"
        else -> "$daysLeft days left"
    }
}
