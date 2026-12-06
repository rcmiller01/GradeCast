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
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.session.SlotCaptureState
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import kotlin.test.assertEquals

// Real-emulator Compose rendering with generated JPEGs and controlled callbacks.
// This does not launch Android's system photo picker or prove foldable posture.
@RunWith(AndroidJUnit4::class)
class SuppliedPhotoUiInstrumentedTest {
    @get:Rule val composeRule = createComposeRule()
    @get:Rule val testName = org.junit.rules.TestName()
    @org.junit.After fun saveEmulatorScreenshot() {
        val instrumentation = androidx.test.platform.app.InstrumentationRegistry.getInstrumentation()
        val directory = File(instrumentation.targetContext.filesDir, "emulator_acceptance_screens").apply { mkdirs() }
        instrumentation.uiAutomation.takeScreenshot()?.let { bitmap ->
            File(directory, testName.methodName + ".png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
            bitmap.recycle()
        }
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
            // Dispatchers.IO bitmap decode is not controlled by Compose's clock.
            composeRule.waitUntil(timeoutMillis = 5_000) {
                composeRule.onAllNodesWithContentDescription("Captured comic photo").fetchSemanticsNodes().isNotEmpty()
            }
            composeRule.onNodeWithContentDescription("Captured comic photo").assertIsDisplayed()
        } finally {
            file.delete()
        }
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
        // Captured slot shows a thumbnail placeholder labeled by its prefix.
        composeRule.onNodeWithText("fr").assertIsDisplayed()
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
}
