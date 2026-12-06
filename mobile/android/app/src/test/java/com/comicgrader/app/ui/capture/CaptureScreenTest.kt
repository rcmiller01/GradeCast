package com.comicgrader.app.ui.capture

import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.graphics.toArgb
import android.graphics.Bitmap
import android.media.ExifInterface
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.session.SlotCaptureState
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import java.io.File
import kotlin.test.assertEquals

// Hardware-free compose tests: CaptureContent renders served-plan state and the
// overlay test exercises the same Canvas contract used above PreviewView.
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class CaptureScreenTest {

    @get:Rule
    val composeRule = createComposeRule()

    @Test
    @org.robolectric.annotation.GraphicsMode(org.robolectric.annotation.GraphicsMode.Mode.NATIVE)
    fun zeroHeightGuideDuringCameraReturnDoesNotCrashDrawing() {
        androidx.compose.ui.graphics.drawscope.CanvasDrawScope().draw(
            androidx.compose.ui.unit.Density(1f), androidx.compose.ui.unit.LayoutDirection.Ltr,
            androidx.compose.ui.graphics.Canvas(androidx.compose.ui.graphics.ImageBitmap(300, 200)),
            androidx.compose.ui.geometry.Size(300f, 0f),
        ) { drawCaptureGuide(com.comicgrader.app.detection.Archetype.ANGLED, "left") }
    }

    @Test
    @org.robolectric.annotation.GraphicsMode(org.robolectric.annotation.GraphicsMode.Mode.NATIVE)
    fun angledSpineIsDrawnOnLongBottomEdge() {
        val bitmap = androidx.compose.ui.graphics.ImageBitmap(600, 450)
        androidx.compose.ui.graphics.drawscope.CanvasDrawScope().draw(
            androidx.compose.ui.unit.Density(1f), androidx.compose.ui.unit.LayoutDirection.Ltr,
            androidx.compose.ui.graphics.Canvas(bitmap), androidx.compose.ui.geometry.Size(600f, 450f),
        ) { drawCaptureGuide(com.comicgrader.app.detection.Archetype.ANGLED, "bottom") }
        val quad = com.comicgrader.app.detection.GuideOverlayGeometry.targetQuad(
            com.comicgrader.app.detection.Archetype.ANGLED, 600.0, 450.0)
        val pixels = bitmap.toPixelMap()
        val bottomX = ((quad.bottomLeft.x + quad.bottomRight.x) / 2).toInt()
        assertEquals(0xFFFFD166.toInt(), pixels[bottomX, quad.bottomLeft.y.toInt()].toArgb())
        val sideX = ((quad.topLeft.x + quad.bottomLeft.x) / 2).toInt()
        val sideY = ((quad.topLeft.y + quad.bottomLeft.y) / 2).toInt()
        kotlin.test.assertNotEquals(0xFFFFD166.toInt(), pixels[sideX, sideY].toArgb())
    }

    @Test
    fun instructionEdgesMatchAllFourTestPhotoOrientations() {
        val flat = com.comicgrader.app.detection.Archetype.FLAT
        val angled = com.comicgrader.app.detection.Archetype.ANGLED
        assertEquals("left", instructionSpineSide("front_flat", flat))
        assertEquals("bottom", instructionSpineSide("front_angled", angled))
        assertEquals("right", instructionSpineSide("back_flat", flat))
        assertEquals("bottom", instructionSpineSide("back_angled", angled))
        // The back is photographed upright like the front: portrait guide, spine on the right.
        val back = instructionGuideQuad(flat, 600.0, 450.0, "right")
        kotlin.test.assertTrue(back.topRight.x - back.topLeft.x < back.bottomLeft.y - back.topLeft.y)
    }

    @Test
    @org.robolectric.annotation.GraphicsMode(org.robolectric.annotation.GraphicsMode.Mode.NATIVE)
    fun backFlatSpineIsDrawnOnTheRightEdge() {
        val bitmap = androidx.compose.ui.graphics.ImageBitmap(600, 450)
        val flat = com.comicgrader.app.detection.Archetype.FLAT
        androidx.compose.ui.graphics.drawscope.CanvasDrawScope().draw(
            androidx.compose.ui.unit.Density(1f), androidx.compose.ui.unit.LayoutDirection.Ltr,
            androidx.compose.ui.graphics.Canvas(bitmap), androidx.compose.ui.geometry.Size(600f, 450f),
        ) { drawCaptureGuide(flat, instructionSpineSide("back_flat", flat)) }
        val quad = instructionGuideQuad(flat, 600.0, 450.0, "right")
        val pixels = bitmap.toPixelMap()
        assertEquals(0xFFFFD166.toInt(), pixels[quad.topRight.x.toInt(), ((quad.topRight.y + quad.bottomRight.y) / 2).toInt()].toArgb())
        kotlin.test.assertNotEquals(0xFFFFD166.toInt(), pixels[((quad.topLeft.x + quad.topRight.x) / 2).toInt(), quad.topLeft.y.toInt()].toArgb())
    }

    @Test
    fun configLoadingIsVisibleWithoutCameraControlsOrRetry() {
        composeRule.setContent {
            ComicGraderTheme {
                CaptureConfigStatusContent(CaptureConfigStatus.Loading, {})
            }
        }
        composeRule.onNodeWithText("Loading capture settings…").assertIsDisplayed()
        composeRule.onAllNodesWithText("Retry").assertCountEquals(0)
        composeRule.onAllNodesWithText("Not ready").assertCountEquals(0)
    }

    @Test
    fun configFailureOffersOneRetryAndExplainsPhotosAreNotSubmitted() {
        var retries = 0
        composeRule.setContent {
            ComicGraderTheme {
                CaptureConfigStatusContent(CaptureConfigStatus.Error, { retries++ })
            }
        }
        composeRule.onNodeWithText("Couldn’t load capture settings").assertIsDisplayed()
        composeRule.onNodeWithText("Retry only reloads settings. It won’t submit photos or reset your scan.")
            .assertIsDisplayed()
        composeRule.onAllNodesWithText("Retry").assertCountEquals(1)
        composeRule.onNodeWithText("Retry").assertIsEnabled().performClick()
        assertEquals(1, retries)
        composeRule.onAllNodesWithText("Not ready").assertCountEquals(0)
    }

    @Test
    fun readyConfigShowsNoConnectionWarning() {
        composeRule.setContent {
            CaptureConfigStatusContent(CaptureConfigStatus.Ready, {})
        }
        composeRule.onAllNodesWithText("Retry").assertCountEquals(0)
        composeRule.onAllNodesWithText("Loading capture settings…").assertCountEquals(0)
        composeRule.onAllNodesWithText("Couldn’t load capture settings").assertCountEquals(0)
    }

    @Test
    fun capturedBitmapDecodeAppliesExifOrientation() {
        val file = File.createTempFile("capture_review", ".jpg")
        try {
            file.outputStream().use { output ->
                Bitmap.createBitmap(80, 40, Bitmap.Config.ARGB_8888)
                    .compress(Bitmap.CompressFormat.JPEG, 90, output)
            }
            ExifInterface(file.absolutePath).apply {
                setAttribute(
                    ExifInterface.TAG_ORIENTATION,
                    ExifInterface.ORIENTATION_ROTATE_90.toString(),
                )
                saveAttributes()
            }

            val decoded = checkNotNull(loadCapturedBitmap(file.absolutePath))
            assertEquals(40, decoded.width)
            assertEquals(80, decoded.height)
            decoded.recycle()
        } finally {
            file.delete()
        }
    }

    @Test
    fun capturedStillReviewOwnsTheFrameSemantics() {
        val file = File.createTempFile("capture_review_ui", ".jpg")
        try {
            file.outputStream().use { output ->
                Bitmap.createBitmap(80, 120, Bitmap.Config.ARGB_8888)
                    .compress(Bitmap.CompressFormat.JPEG, 90, output)
            }
            composeRule.setContent {
                ComicGraderTheme {
                    CapturedStillReview(file.absolutePath)
                }
            }

            composeRule.onNodeWithContentDescription("Captured photo review").assertIsDisplayed()
            composeRule.onNodeWithContentDescription("Captured comic photo").assertIsDisplayed()
        } finally {
            file.delete()
        }
    }

    private fun uiState(
        vararg captured: Pair<String, SlotCaptureState>,
        selected: String,
        ready: Boolean = true,
    ): CaptureUiState {
        val slots = captured.map { (id, state) ->
            com.comicgrader.app.session.SlotState(
                slot = com.comicgrader.app.network.SlotPlanSlot(
                    id = id,
                    archetype = "flat",
                    order = captured.indexOfFirst { it.first == id } + 1,
                    requiredForCapture = true,
                    requiredForFinalization = true,
                    guideTextKey = null,
                    guide = com.comicgrader.app.network.SlotGuide(
                        title = id,
                        body = "guide for $id",
                    ),
                ),
                capture = state,
            )
        }
        return CaptureUiState(
            configStatus = CaptureConfigStatus.Ready,
            slots = slots,
            selectedSlotId = selected,
            readyForCapture = ready,
            sessionActive = true,
            captureBackendReady = true,
        )
    }

    @Test
    fun tabsRenderFromFixturePlan() {
        val state = uiState(
            "front_flat" to SlotCaptureState.Empty,
            "front_angled" to SlotCaptureState.Empty,
            "back_flat" to SlotCaptureState.Empty,
            selected = "front_flat",
        )
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(
                    uiState = state,
                    guideText = "guide for front_flat",
                    onSlotSelected = {},
                    onShutter = {},
                )
            }
        }
        listOf("front_flat", "front_angled", "back_flat").forEach { id ->
            composeRule.onAllNodesWithText(id)[0].assertIsDisplayed()
        }
        composeRule.onNodeWithText("guide for front_flat").assertIsDisplayed()
    }

    private fun retakeState(selected: String) = uiState(
        "front_flat" to SlotCaptureState.Empty,
        "front_angled" to SlotCaptureState.Empty,
        "back_flat" to SlotCaptureState.Empty,
        "back_angled" to SlotCaptureState.Empty,
        "centerfold" to SlotCaptureState.Empty,
        selected = selected,
    )

    @Test
    fun singleBackAngledRetakeUsesVisibleTabIndex() {
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(retakeState("back_angled"), null, {}, {},
                    visibleSlotIds = setOf("back_angled"))
            }
        }
        composeRule.onNodeWithText("back_angled").assertIsDisplayed().assertIsSelected()
        composeRule.onAllNodesWithText("front_flat").assertCountEquals(0)
    }

    @Test
    fun nonContiguousRetakeTabsKeepSelectionAndCallbackInSync() {
        val state = androidx.compose.runtime.mutableStateOf(retakeState("centerfold"))
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(state.value, null, { state.value = state.value.copy(selectedSlotId = it) }, {},
                    visibleSlotIds = setOf("front_angled", "centerfold"))
            }
        }
        composeRule.onNodeWithText("centerfold").assertIsSelected()
        composeRule.onNodeWithText("front_angled").performClick().assertIsSelected()
        assertEquals("front_angled", state.value.selectedSlotId)
    }

    @Test
    fun emptyRetakeFilterDoesNotRenderAnEmptyTabRow() {
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(retakeState("back_angled"), null, {}, {}, visibleSlotIds = emptySet())
            }
        }
        composeRule.waitForIdle()
        composeRule.onAllNodesWithText("back_angled").assertCountEquals(0)
    }

    @Test
    fun shutterEnabledWithoutDetectorReady() {
        val manualState = uiState("front_flat" to SlotCaptureState.Empty, selected = "front_flat", ready = false)
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(manualState, null, {}, {})
            }
        }
        composeRule.onNodeWithText("Capture").assertIsEnabled()
    }

    @Test
    fun shutterEnabledWhenReady() {
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(
                    uiState("front_flat" to SlotCaptureState.Empty, selected = "front_flat"),
                    null, {}, {},
                )
            }
        }
        composeRule.onNodeWithText("Capture").assertIsEnabled()
    }

    @Test
    fun shutterEnabledDuringReadyDwellWithoutLockingPrompt() {
        val state = uiState(
            "front_flat" to SlotCaptureState.Empty,
            selected = "front_flat",
            ready = false,
        ).copy(framingHolding = true)
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(state, null, {}, {})
            }
        }
        composeRule.onAllNodesWithText("Locking... hold steady").assertCountEquals(0)
        composeRule.onNodeWithText("Capture").assertIsEnabled()
    }

    @Test
    fun angleAndReadinessUpdatesDoNotMoveTheManualShutter() {
        val state = androidx.compose.runtime.mutableStateOf(
            uiState("front_angled" to SlotCaptureState.Empty, selected = "front_angled", ready = false),
        )
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(state.value, "Photograph the cover from the side.", {}, {})
            }
        }
        val initialBounds = composeRule.onNodeWithText("Capture").fetchSemanticsNode().boundsInRoot
        for ((message, holding, ready) in listOf(
            Triple("Move the phone higher to find the angle", false, false),
            Triple("Calibrate from the flat photo first", true, false),
            Triple(null, false, true),
            Triple("Hold steady", false, false),
        )) {
            composeRule.runOnIdle {
                state.value = state.value.copy(
                    guidanceMessage = message, framingHolding = holding, readyForCapture = ready,
                )
            }
            composeRule.onNodeWithText("Capture").assertIsEnabled()
            assertEquals(initialBounds, composeRule.onNodeWithText("Capture").fetchSemanticsNode().boundsInRoot)
            message?.let { composeRule.onAllNodesWithText(it).assertCountEquals(0) }
            composeRule.onAllNodesWithText("Ready").assertCountEquals(0)
            composeRule.onAllNodesWithText("Locking... hold steady").assertCountEquals(0)
        }
    }

    @Test
    fun centerfoldOverlayIsPresentAsAStaticGuide() {
        composeRule.setContent {
            ComicGraderTheme {
                CaptureGuideOverlay(
                    archetype = com.comicgrader.app.detection.Archetype.CENTERFOLD,
                )
            }
        }
        composeRule
            .onNodeWithContentDescription("centerfold framing guide")
            .assertIsDisplayed()
    }

    @Test
    fun pendingReviewLocksOtherTabsAndCapturedSlotsShowThumbnails() {
        var selected: String? = null
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(
                    uiState(
                        "front_flat" to SlotCaptureState.Captured,
                        "back_flat" to SlotCaptureState.Empty,
                        selected = "front_flat",
                    ),
                    guideText = null,
                    onSlotSelected = { selected = it },
                    onShutter = {},
                )
            }
        }
        composeRule.onAllNodesWithText("back_flat")[0].assertIsNotEnabled().performClick()
        assertEquals(null, selected)
        // A restored slot without a retained file is explicitly unavailable, not a fake thumbnail.
        composeRule.onNodeWithContentDescription("front flat photo unavailable").assertIsDisplayed()
    }

    // WO-B: Camera2 feature-detect degrade renders as an informational chip.
    @Test
    fun missingCapabilitiesRenderInformationalChip() {
        val state = uiState("front_flat" to SlotCaptureState.Empty, selected = "front_flat")
            .copy(
                cameraFeatures = com.comicgrader.app.camera.CameraFeatureSupport(
                    manualExposureAvailable = false,
                    focusLockAvailable = false,
                ),
            )
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(state, null, {}, {})
            }
        }
        composeRule
            .onNodeWithText(
                "This camera does not support manual exposure or focus lock. Capture still works without them.",
            )
            .assertIsDisplayed()
    }

    @Test
    fun fullCapabilitiesRenderNoChip() {
        val state = uiState("front_flat" to SlotCaptureState.Empty, selected = "front_flat")
            .copy(
                cameraFeatures = com.comicgrader.app.camera.CameraFeatureSupport(
                    manualExposureAvailable = true,
                    focusLockAvailable = true,
                ),
            )
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(state, null, {}, {})
            }
        }
        composeRule.onAllNodesWithText("manual exposure", substring = true).assertCountEquals(0)
    }

    // WO-B: typed capture failure surfaces with a retry hint, never silently.
    @Test
    fun captureFailureRendersTypedErrorWithRetryHint() {
        val state = uiState("front_flat" to SlotCaptureState.Empty, selected = "front_flat")
            .copy(captureError = CaptureError.StillFailed("sensor busy"))
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(state, null, {}, {})
            }
        }
        composeRule
            .onNodeWithText(
                "Capture failed (sensor busy). Press Capture to retry.",
            )
            .assertIsDisplayed()
    }

    @Test
    fun suppliedPhotoActionsFollowSelectionReviewRetakeAndAcceptance() {
        val empty = uiState("front_flat" to SlotCaptureState.Empty, selected = "front_flat")
        val state = androidx.compose.runtime.mutableStateOf(empty)
        var selections = 0
        var rejections = 0
        var accepts = 0
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(state.value, null, {}, {
                    selections++
                    state.value = uiState("front_flat" to SlotCaptureState.Captured, selected = "front_flat")
                }, onReject = {
                    assertEquals(com.comicgrader.app.telemetry.RetakeReason.OTHER_UNSPECIFIED, it)
                    rejections++
                    state.value = empty
                }, onAccept = {
                    accepts++
                    state.value = uiState("front_flat" to SlotCaptureState.Accepted, selected = "front_flat")
                        .copy(readyToSubmit = true)
                }, suppliedPhotos = true)
            }
        }
        composeRule.onNodeWithText("Select photo").assertIsEnabled().performClick()
        composeRule.onNodeWithText("Review selected photo").assertIsDisplayed()
        composeRule.onAllNodesWithText("Capture").assertCountEquals(0)
        composeRule.onAllNodesWithText("Select photo").assertCountEquals(0)
        composeRule.onAllNodesWithText("Retake: edge").assertCountEquals(0)
        composeRule.onAllNodesWithText("Assign to this view").assertCountEquals(0)
        composeRule.onNodeWithText("Retake").performClick()
        composeRule.onNodeWithText("Select photo").performClick()
        composeRule.onNodeWithText("Accept").performClick()
        composeRule.onNodeWithText("Accepted").assertIsNotEnabled()
        composeRule.onNodeWithText("Submit scan").assertIsEnabled()
        assertEquals(2, selections)
        assertEquals(1, rejections)
        assertEquals(1, accepts)
    }

    @Test
    fun suppliedPhotoSelectionLocksDuringImportAndRecovery() {
        val empty = uiState("front_flat" to SlotCaptureState.Empty, selected = "front_flat")
        val state = androidx.compose.runtime.mutableStateOf(empty.copy(captureInFlight = true))
        composeRule.setContent {
            ComicGraderTheme { CaptureContent(state.value, null, {}, {}, suppliedPhotos = true) }
        }
        composeRule.onNodeWithText("Select photo").assertIsNotEnabled()
        state.value = empty.copy(recoveryBlocked = true)
        composeRule.onNodeWithText("Select photo").assertIsNotEnabled()
        state.value = empty
        composeRule.onNodeWithText("Select photo").assertIsEnabled()
    }

    // ---- WO-G P1-2: capture completion actions ---------------------------

    @Test
    fun capturedSlotShowsReviewActionsAndBothFire() {
        var accepts = 0
        var rejects = 0
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(
                    uiState("front_flat" to SlotCaptureState.Captured, selected = "front_flat"),
                    guideText = null,
                    onSlotSelected = {},
                    onShutter = {},
                    onReject = { rejects++ },
                    onAccept = { accepts++ },
                )
            }
        }
        composeRule.onNodeWithText("Review captured photo").assertIsDisplayed()
        composeRule.onNodeWithText("Retake").assertIsDisplayed().assertIsEnabled().performClick()
        composeRule.onNodeWithText("Retake: edge").assertIsDisplayed().assertIsEnabled()
        composeRule.onNodeWithText("Accept complete").performClick()
        composeRule.onAllNodesWithText("Capture").assertCountEquals(0)
        assertEquals(1, rejects)
        assertEquals(1, accepts)
    }

    @Test
    fun reviewActionsHiddenForEmptyOrAcceptedSlot() {
        val state = uiState(
            "front_flat" to SlotCaptureState.Accepted,
            selected = "front_flat",
        )
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(state, null, {}, {})
            }
        }
        composeRule.onAllNodesWithText("Accept complete").assertCountEquals(0)
        composeRule.onAllNodesWithText("Retake").assertCountEquals(0)
    }

    @Test
    fun suppliedSetConfirmationCancelsWithoutSubmittingAndOnlyExplicitConfirmationSubmits() {
        var submits = 0
        var cancels = 0
        val show = androidx.compose.runtime.mutableStateOf(true)
        composeRule.setContent {
            ComicGraderTheme {
                if (show.value) SuppliedPhotoSubmissionConfirmation(
                    onCancel = { cancels++; show.value = false },
                    onConfirm = { submits++; show.value = false },
                )
            }
        }
        composeRule.onNodeWithText("Submit this comic?").assertIsDisplayed()
        composeRule.onNodeWithText("Keep reviewing").performClick()
        assertEquals(1, cancels)
        assertEquals(0, submits)
        composeRule.onAllNodesWithText("Confirm and submit").assertCountEquals(0)
        show.value = true
        composeRule.onNodeWithText("Confirm and submit").performClick()
        assertEquals(1, submits)
        assertEquals(1, cancels)
    }

    @Test
    fun submitHiddenUntilReadyThenFires() {
        var submits = 0
        val capturing = uiState(
            "front_flat" to SlotCaptureState.Accepted,
            selected = "front_flat",
        )
        val state = androidx.compose.runtime.mutableStateOf(capturing)
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(
                    state.value,
                    null,
                    {},
                    {},
                    onSubmit = { submits++ },
                )
            }
        }
        // Not ReadyToSubmit: no Submit affordance anywhere.
        composeRule.onAllNodesWithText("Submit scan").assertCountEquals(0)
        state.value = capturing.copy(readyToSubmit = true)
        composeRule.onNodeWithText("Submit scan").assertIsDisplayed()
        composeRule.onNodeWithText("Submit scan").performClick()
        assertEquals(1, submits)
    }

    // WO-G P1-4: detector-unavailable mode shows its explanatory banner.
    @Test
    fun detectorUnavailableRendersBanner() {
        val state = uiState("front_flat" to SlotCaptureState.Empty, selected = "front_flat")
            .copy(detectorAvailable = false)
        composeRule.setContent {
            ComicGraderTheme {
                CaptureContent(state, null, {}, {})
            }
        }
        composeRule
            .onNodeWithText(
                com.comicgrader.app.detection.FramingEngine.DETECTOR_MESSAGE,
            )
            .assertIsDisplayed()
    }

    // WO-G P1-4: manual mode enables the shutter even though Ready never held.
    @Test
    fun detectorUnavailableEnablesManualShutter() {
        val state = uiState(
            "front_flat" to SlotCaptureState.Empty,
            selected = "front_flat",
            ready = false,
        ).copy(detectorAvailable = false)
        org.junit.Assert.assertTrue(state.shutterEnabled)
        val floorOnly = uiState(
            "front_flat" to SlotCaptureState.Empty,
            selected = "front_flat",
            ready = false,
        ).copy(capabilityFloorActive = true)
        org.junit.Assert.assertTrue(floorOnly.shutterEnabled)
        // Session inactive still disables it.
        val inactive = state.copy(sessionActive = false)
        org.junit.Assert.assertFalse(inactive.shutterEnabled)
    }
}
