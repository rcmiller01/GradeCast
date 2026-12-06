package com.comicgrader.app.camera

import java.time.LocalDateTime
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.format.ResolverStyle

/** A timestamp consistency rule, not an assertion of image authenticity. */
object CaptureRecency {
    const val MAX_AGE_MS = 60L * 60 * 1000
    private const val EXIF_PRECISION_MS = 1000L
    private val format = DateTimeFormatter.ofPattern("uuuu:MM:dd HH:mm:ss")
        .withResolverStyle(ResolverStyle.STRICT)

    fun parseExif(original: String?, offset: String?, launchOffsetSeconds: Int): Long? = runCatching {
        val local = LocalDateTime.parse(requireNotNull(original), format)
        val zone = if (offset.isNullOrBlank()) ZoneOffset.ofTotalSeconds(launchOffsetSeconds)
            else ZoneOffset.of(offset)
        local.toInstant(zone).toEpochMilli()
    }.getOrNull()

    fun problem(openedAtMs: Long, captureAtMs: Long?, checkedAtMs: Long): String? = when {
        openedAtMs <= 0 -> "The camera session timestamp is missing. Please retake this photo."
        captureAtMs == null -> "This file has no readable capture timestamp. Select the original camera photo or retake it."
        checkedAtMs < openedAtMs -> "The device clock changed during capture. Please retake this photo."
        captureAtMs < openedAtMs - EXIF_PRECISION_MS -> "This photo predates the current camera attempt. Select the new photo or retake it."
        captureAtMs > checkedAtMs + EXIF_PRECISION_MS -> "The photo timestamp is in the future. Check the device clock and retake it."
        checkedAtMs - captureAtMs > MAX_AGE_MS -> "This photo is over one hour old. Please retake it before uploading."
        else -> null
    }
}
