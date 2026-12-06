package com.comicgrader.app.camera

import android.app.Activity
import android.content.pm.ActivityInfo
import android.graphics.Bitmap
import android.media.ExifInterface
import android.view.Surface
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageCapture
import androidx.camera.core.Preview
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.annotation.Config
import java.io.File
import kotlin.test.assertEquals
import kotlin.test.assertTrue

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class CaptureOrientationPolicyTest {

    @Test
    fun captureLockRestoresThePreviousActivityPolicy() {
        val activity = Robolectric.buildActivity(Activity::class.java).setup().get()
        activity.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
        val lock = CaptureOrientationLock(activity)

        lock.lock()
        assertEquals(ActivityInfo.SCREEN_ORIENTATION_LOCKED, activity.requestedOrientation)

        lock.restore()
        assertEquals(ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED, activity.requestedOrientation)
    }

    @Test
    fun oneRotationSourceUpdatesAllCameraUseCases() {
        val preview = Preview.Builder().build()
        val analysis = ImageAnalysis.Builder().build()
        val imageCapture = ImageCapture.Builder().build()

        applyCameraTargetRotation(Surface.ROTATION_270, preview, analysis, imageCapture)

        assertEquals(Surface.ROTATION_270, preview.targetRotation)
        assertEquals(Surface.ROTATION_270, analysis.targetRotation)
        assertEquals(Surface.ROTATION_270, imageCapture.targetRotation)
    }

    @Test
    fun jpegOrientationValidationReportsReadingDimensions() {
        val file = File.createTempFile("capture_orientation", ".jpg")
        try {
            file.outputStream().use { output ->
                Bitmap.createBitmap(120, 80, Bitmap.Config.ARGB_8888)
                    .compress(Bitmap.CompressFormat.JPEG, 90, output)
            }
            ExifInterface(file.absolutePath).apply {
                setAttribute(
                    ExifInterface.TAG_ORIENTATION,
                    ExifInterface.ORIENTATION_ROTATE_90.toString(),
                )
                saveAttributes()
            }

            val evidence = JpegOrientationValidator.validate(file).getOrThrow()
            assertEquals(120, evidence.rawWidth)
            assertEquals(80, evidence.rawHeight)
            assertEquals(80, evidence.orientedWidth)
            assertEquals(120, evidence.orientedHeight)
            assertEquals(ExifInterface.ORIENTATION_ROTATE_90, evidence.exifOrientation)
        } finally {
            file.delete()
        }
    }

    @Test
    fun jpegWithoutOrientationIsMadeExplicitlyNormal() {
        val file = File.createTempFile("capture_no_orientation", ".jpg")
        try {
            file.outputStream().use { output ->
                Bitmap.createBitmap(80, 120, Bitmap.Config.ARGB_8888)
                    .compress(Bitmap.CompressFormat.JPEG, 90, output)
            }

            val evidence = JpegOrientationValidator.validate(file).getOrThrow()
            assertEquals(ExifInterface.ORIENTATION_NORMAL, evidence.exifOrientation)
            assertEquals(
                ExifInterface.ORIENTATION_NORMAL,
                ExifInterface(file.absolutePath).getAttributeInt(
                    ExifInterface.TAG_ORIENTATION,
                    ExifInterface.ORIENTATION_UNDEFINED,
                ),
            )
        } finally {
            file.delete()
        }
    }

    @Test
    fun invalidJpegFailsBeforeItCanBeBoundForUpload() {
        val file = File.createTempFile("capture_invalid", ".jpg")
        try {
            file.writeText("not a jpeg")
            assertTrue(JpegOrientationValidator.validate(file).isFailure)
        } finally {
            file.delete()
        }
    }

    @Test
    fun completedJpegIsSealedBeforeSuccessIsPublished() {
        val file = File.createTempFile("capture_seal_order", ".jpg")
        try {
            file.outputStream().use { output ->
                Bitmap.createBitmap(80, 120, Bitmap.Config.ARGB_8888)
                    .compress(Bitmap.CompressFormat.JPEG, 90, output)
            }
            val events = mutableListOf<String>()
            var successEvidence: JpegOrientationEvidence? = null
            sealCapturedJpeg(
                targetFile = file,
                durability = CaptureFileDurability { sealed ->
                    events += "seal"
                    assertTrue(sealed.isFile)
                },
                onSuccess = { evidence ->
                    events += "success"
                    successEvidence = evidence
                },
                onValidationFailure = { cause -> kotlin.error("unexpected validation failure: ${cause.message}") },
                onDurabilityFailure = { cause -> kotlin.error("unexpected durability failure: ${cause.message}") },
            )

            assertEquals(listOf("seal", "success"), events)
            assertTrue(successEvidence != null)
        } finally {
            file.delete()
        }
    }

    @Test
    fun durabilityFailureFailsClosedAndRetainsTheJpeg() {
        val file = File.createTempFile("capture_seal_failure", ".jpg")
        try {
            file.outputStream().use { output ->
                Bitmap.createBitmap(80, 120, Bitmap.Config.ARGB_8888)
                    .compress(Bitmap.CompressFormat.JPEG, 90, output)
            }
            var success = false
            var failure: Throwable? = null
            sealCapturedJpeg(
                targetFile = file,
                durability = CaptureFileDurability { error("sync unavailable") },
                onSuccess = { success = true },
                onValidationFailure = { cause -> kotlin.error("unexpected validation failure: ${cause.message}") },
                onDurabilityFailure = { error -> failure = error },
            )

            assertTrue(!success)
            assertTrue(failure != null)
            assertTrue(file.isFile, "durability failure must retain the native JPEG")
        } finally {
            file.delete()
        }
    }
}
