package com.comicgrader.app.ui.capture

import com.comicgrader.app.detection.Archetype

// CAPTURE_UPRIGHT_GUIDE (BuildConfig, default false): ask for upright cover shots,
// spine on the left for the front and on the right for the back, which is what the
// server's spine rules assume. Text only plus the existing fixed guide's spine
// marker; no rotation, no on-device OCR, and the uploaded photo is unchanged.
// The served guide copy (guide_strings.json) is shown as before; the upright line
// is added under it. Wording is a draft for Robert.

private const val FRONT_UPRIGHT = "Hold the book upright, spine on the left"
private const val BACK_UPRIGHT = "Hold the book upright, spine on the right"

/** The upright line for a flat cover shot, or null (flag off, angled, centrefold, other slots). */
internal fun uprightGuideLine(slotId: String?, enabled: Boolean): String? = if (!enabled) null else when (slotId) {
    "front_flat" -> FRONT_UPRIGHT
    "back_flat" -> BACK_UPRIGHT
    else -> null
}

/** The served guide text with the upright line under it when the flag is on. */
internal fun guideWithUprightLine(served: String?, slotId: String?, enabled: Boolean): String? {
    val line = uprightGuideLine(slotId, enabled) ?: return served
    return if (served.isNullOrBlank()) line else "$served\n$line"
}

/**
 * The system-camera flow's per-shot instruction. Matches the backend: covers upright,
 * spine on the left for the front and on the right for the back; angled shots are taken
 * from the spine side with the book where the flat shot left it.
 */
internal fun stockInstruction(archetype: Archetype?, slotId: String?): String = when (archetype) {
    Archetype.ANGLED -> "Keep the book flat, spine on the side nearest you. Photograph the whole cover from the side."
    Archetype.CENTERFOLD -> "Open to the centerfold and include the fold and both staples."
    else -> if (slotId == "back_flat")
        "Spine on the right, text the right way up. Keep the phone square to the cover and include every edge."
    else "Keep the cover upright with the spine along the left SPINE edge. Hold the phone square to the cover and include every edge."
}
