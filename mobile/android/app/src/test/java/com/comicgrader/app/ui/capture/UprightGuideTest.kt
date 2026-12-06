package com.comicgrader.app.ui.capture

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.BuildConfig
import com.comicgrader.app.detection.Archetype
import com.comicgrader.app.session.SlotCaptureState
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull

// CAPTURE_UPRIGHT_GUIDE: optional upright-orientation line under the served
// guide, and a spine marker on the flat guide's upright edge. Off by default.
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class UprightGuideTest {

    @get:Rule
    val composeRule = createComposeRule()

    internal val slots = listOf(
        "front_flat" to Archetype.FLAT,
        "front_angled" to Archetype.ANGLED,
        "back_flat" to Archetype.FLAT,
        "back_angled" to Archetype.ANGLED,
        "centerfold" to Archetype.CENTERFOLD,
    )

    @Test
    fun flagIsOffByDefault() {
        assertFalse(BuildConfig.CAPTURE_UPRIGHT_GUIDE)
    }

    @Test
    fun flagOffLeavesServedGuideUnchanged() {
        slots.forEach { (id, _) ->
            assertEquals("served $id", guideWithUprightLine("served $id", id, enabled = false))
            assertNull(uprightGuideLine(id, enabled = false))
        }
        assertNull(guideWithUprightLine(null, "back_flat", enabled = false))
    }

    @Test
    fun flagOnAddsAnUprightLineToFlatShotsOnly() {
        assertEquals("Hold the book upright, spine on the left", uprightGuideLine("front_flat", true))
        assertEquals("Hold the book upright, spine on the right", uprightGuideLine("back_flat", true))
        // Angled shots are taken from the spine side; an "upright" line would contradict them.
        assertNull(uprightGuideLine("front_angled", true))
        assertNull(uprightGuideLine("back_angled", true))
        assertNull(uprightGuideLine("centerfold", true))
        assertEquals("served\nHold the book upright, spine on the right",
            guideWithUprightLine("served", "back_flat", true))
        assertEquals("served", guideWithUprightLine("served", "back_angled", true))
    }

    @Test
    fun spineMarkersMatchTheBackend() {
        assertEquals("left", instructionSpineSide("front_flat", Archetype.FLAT))
        assertEquals("right", instructionSpineSide("back_flat", Archetype.FLAT))
        assertEquals("bottom", instructionSpineSide("front_angled", Archetype.ANGLED))
        assertEquals("bottom", instructionSpineSide("back_angled", Archetype.ANGLED))
        assertNull(instructionSpineSide("centerfold", Archetype.CENTERFOLD))
    }

    @Test
    fun stockInstructionsNeverSaySidewaysForFlatShots() {
        assertEquals("Keep the cover upright with the spine along the left SPINE edge. Hold the phone square to the cover and include every edge.",
            stockInstruction(Archetype.FLAT, "front_flat"))
        assertEquals("Spine on the right, text the right way up. Keep the phone square to the cover and include every edge.",
            stockInstruction(Archetype.FLAT, "back_flat"))
        assertEquals("Keep the book flat, spine on the side nearest you. Photograph the whole cover from the side.",
            stockInstruction(Archetype.ANGLED, "back_angled"))
        assertEquals("Open to the centerfold and include the fold and both staples.",
            stockInstruction(Archetype.CENTERFOLD, "centerfold"))
        listOf("front_flat", "back_flat").forEach {
            kotlin.test.assertFalse(stockInstruction(Archetype.FLAT, it).contains("sideways", ignoreCase = true))
        }
    }

    @Test
    fun flagOffCaptureContentShowsOnlyTheServedGuide() {
        val state = state("back_flat")
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(
                    uiState = state,
                    guideText = guideWithUprightLine("guide for back_flat", "back_flat", enabled = false),
                    onSlotSelected = {},
                    onShutter = {},
                )
            }
        }
        composeRule.onNodeWithText("guide for back_flat").assertIsDisplayed()
        composeRule.onAllNodesWithText("Hold the book upright", substring = true).assertCountEquals(0)
    }

    internal fun state(selected: String): CaptureUiState {
        val all = slots.mapIndexed { index, (id, archetype) ->
            com.comicgrader.app.session.SlotState(
                slot = com.comicgrader.app.network.SlotPlanSlot(
                    id = id,
                    archetype = archetype.name.lowercase(),
                    order = index + 1,
                    requiredForCapture = true,
                    requiredForFinalization = true,
                    guideTextKey = null,
                    guide = com.comicgrader.app.network.SlotGuide(title = id, body = SERVED[id] ?: ""),
                ),
                capture = SlotCaptureState.Empty,
            )
        }
        return CaptureUiState(
            configStatus = CaptureConfigStatus.Ready,
            slots = all,
            selectedSlotId = selected,
            readyForCapture = true,
            sessionActive = true,
            captureBackendReady = true,
        )
    }

    internal companion object {
        // Served copy from impressable-node/app/config/guide_strings.json (body only).
        val SERVED = mapOf(
            "front_flat" to "Lay the book flat, spine on the left, and hold the phone level. Fit the whole front cover in the rectangle.",
            "front_angled" to "Keep the book flat and photograph the front from the side. Include the whole cover; the outline is only a guide.",
            "back_flat" to "Turn the book over like a page. Spine on the right, text the right way up. Fit the whole back cover in the rectangle.",
            "back_angled" to "Back cover up, spine on the side nearest you. Photograph it from the side and include the whole cover.",
            "centerfold" to "guide for centerfold",
        )
    }
}
