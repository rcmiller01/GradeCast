package com.comicgrader.app.camera

import android.content.Context
import android.graphics.BitmapFactory
import android.media.ExifInterface
import android.system.Os
import android.system.OsConstants
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.core.content.ContextCompat
import java.io.File
import java.io.RandomAccessFile
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * The seam between the ViewModel and the camera hardware for still capture
 * (WO-B). The shutter press must produce a real JPEG on disk bound to the
 * selected slot BEFORE the slot is marked Captured in session state; unit
 * tests fake this interface so the ordering is provable without a camera.
 */
interface StillCapturer {

    /**
     * Captures a still to [targetFile]. Exactly one call to [onResult] is
     * made, on the caller's executor (main in production).
     */
    fun captureToFile(targetFile: File, onResult: (StillCaptureResult) -> Unit)
}

/** Typed outcome of a still capture. Never a silent success. */
sealed interface StillCaptureResult {
    data class Success(
        val file: File,
        val orientationEvidence: JpegOrientationEvidence? = null,
        val isSuppliedPhoto: Boolean = false,
    ) : StillCaptureResult

    data class Failure(val message: String) : StillCaptureResult
}

data class JpegOrientationEvidence(
    val rawWidth: Int,
    val rawHeight: Int,
    val orientedWidth: Int,
    val orientedHeight: Int,
    val exifOrientation: Int,
)

/**
 * Validates the exact JPEG that will be bound to a slot and uploaded.
 *
 * CameraX may keep sensor pixels and encode the reading orientation in EXIF.
 * The backend applies EXIF transpose at intake, so preserving a validated
 * orientation tag avoids a full-resolution on-device bitmap rewrite.
 */
object JpegOrientationValidator {
    fun validate(file: File, normalizeMissingOrientation: Boolean = true): Result<JpegOrientationEvidence> = runCatching {
        require(file.isFile && file.length() > 0L) { "captured JPEG is missing or empty" }
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(file.absolutePath, bounds)
        require(bounds.outWidth > 0 && bounds.outHeight > 0) { "captured JPEG cannot be decoded" }
        file.inputStream().use { input ->
            require(input.read() == 0xff && input.read() == 0xd8) { "captured file is not a JPEG" }
        }

        val exif = ExifInterface(file.absolutePath)
        var orientation = exif.getAttributeInt(
            ExifInterface.TAG_ORIENTATION,
            ExifInterface.ORIENTATION_UNDEFINED,
        )
        if (orientation == ExifInterface.ORIENTATION_UNDEFINED) {
            if (normalizeMissingOrientation) {
                exif.setAttribute(
                    ExifInterface.TAG_ORIENTATION,
                    ExifInterface.ORIENTATION_NORMAL.toString(),
                )
                exif.saveAttributes()
            }
            // Missing orientation means display as stored; imports must never be rewritten.
            orientation = ExifInterface.ORIENTATION_NORMAL
        }
        require(orientation in VALID_ORIENTATIONS) { "unsupported EXIF orientation $orientation" }
        val swapsAxes = orientation in setOf(
            ExifInterface.ORIENTATION_TRANSPOSE,
            ExifInterface.ORIENTATION_ROTATE_90,
            ExifInterface.ORIENTATION_TRANSVERSE,
            ExifInterface.ORIENTATION_ROTATE_270,
        )
        JpegOrientationEvidence(
            rawWidth = bounds.outWidth,
            rawHeight = bounds.outHeight,
            orientedWidth = if (swapsAxes) bounds.outHeight else bounds.outWidth,
            orientedHeight = if (swapsAxes) bounds.outWidth else bounds.outHeight,
            exifOrientation = orientation,
        )
    }

    private val VALID_ORIENTATIONS = setOf(
        ExifInterface.ORIENTATION_NORMAL,
        ExifInterface.ORIENTATION_FLIP_HORIZONTAL,
        ExifInterface.ORIENTATION_ROTATE_180,
        ExifInterface.ORIENTATION_FLIP_VERTICAL,
        ExifInterface.ORIENTATION_TRANSPOSE,
        ExifInterface.ORIENTATION_ROTATE_90,
        ExifInterface.ORIENTATION_TRANSVERSE,
        ExifInterface.ORIENTATION_ROTATE_270,
    )
}

/**
 * Seals a completed native still before its hash is recorded in the capture
 * ledger.  The seam keeps the ordering and failure path testable without a
 * CameraX provider or a real filesystem.
 */
internal fun interface CaptureFileDurability {
    fun seal(file: File)
}

/** Flushes JPEG bytes and the containing directory entry before handoff. */
internal object AndroidCaptureFileDurability : CaptureFileDurability {
    override fun seal(file: File) {
        RandomAccessFile(file, "rw").use { handle ->
            handle.fd.sync()
        }
        val parent = requireNotNull(file.parentFile) { "captured JPEG has no parent directory" }
        require(parent.isDirectory) { "capture parent is not a directory" }
        val directoryFd = Os.open(
            parent.absolutePath,
            OsConstants.O_RDONLY,
            0,
        )
        try {
            Os.fsync(directoryFd)
        } finally {
            Os.close(directoryFd)
        }
    }
}

/**
 * Validates and seals a CameraX output. Validation failures may delete the
 * invalid file; durability failures deliberately retain it for recovery.
 */
internal fun sealCapturedJpeg(
    targetFile: File,
    durability: CaptureFileDurability,
    onSuccess: (JpegOrientationEvidence) -> Unit,
    onValidationFailure: (Throwable) -> Unit,
    onDurabilityFailure: (Throwable) -> Unit,
) {
    JpegOrientationValidator.validate(targetFile).fold(
        onSuccess = { evidence ->
            val sealFailure = try {
                durability.seal(targetFile)
                null
            } catch (error: Exception) {
                error
            }
            if (sealFailure != null) onDurabilityFailure(sealFailure) else onSuccess(evidence)
        },
        onFailure = onValidationFailure,
    )
}

/**
 * CameraX implementation over an already-bound [ImageCapture] use case. File
 * output only (JPEG); no in-memory byte path, matching WO-A's file-path
 * upload contract (PendingUploadFileStore consumes local paths).
 */
class CameraXStillCapturer internal constructor(
    context: Context,
    private val imageCapture: ImageCapture,
    private val durability: CaptureFileDurability = AndroidCaptureFileDurability,
) : StillCapturer {

    private val executor = ContextCompat.getMainExecutor(context)
    // A serial IO lane prevents JPEG validation/fsync from blocking the
    // CameraX/main callback while bounding concurrent seal work per capturer.
    private val durabilityScope = CoroutineScope(
        SupervisorJob() + Dispatchers.IO.limitedParallelism(1),
    )

    override fun captureToFile(targetFile: File, onResult: (StillCaptureResult) -> Unit) {
        targetFile.parentFile?.mkdirs()
        val options = ImageCapture.OutputFileOptions.Builder(targetFile).build()
        imageCapture.takePicture(
            options,
            executor,
            object : ImageCapture.OnImageSavedCallback {
                override fun onImageSaved(output: ImageCapture.OutputFileResults) {
                    durabilityScope.launch {
                        sealCapturedJpeg(
                            targetFile = targetFile,
                            durability = durability,
                            onSuccess = { evidence ->
                                executor.execute {
                                    onResult(StillCaptureResult.Success(targetFile, evidence))
                                }
                            },
                            onValidationFailure = { error ->
                                targetFile.delete()
                                executor.execute {
                                    onResult(
                                        StillCaptureResult.Failure(
                                            error.message ?: "captured JPEG orientation is invalid",
                                        ),
                                    )
                                }
                            },
                            onDurabilityFailure = { error ->
                                // Keep the bytes for evidence-preserving recovery;
                                // the VM will refuse to bind an unsealed still.
                                executor.execute {
                                    onResult(
                                        StillCaptureResult.Failure(
                                            "captured JPEG could not be durably sealed: " +
                                                (error.message ?: "sync failed"),
                                        ),
                                    )
                                }
                            },
                        )
                    }
                }

                override fun onError(exception: ImageCaptureException) {
                    // Clean up any partial file so failure leaves no ghost image.
                    targetFile.delete()
                    onResult(StillCaptureResult.Failure(exception.message ?: "capture failed"))
                }
            },
        )
    }
}
