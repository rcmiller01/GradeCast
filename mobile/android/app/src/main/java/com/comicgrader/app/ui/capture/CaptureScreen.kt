package com.comicgrader.app.ui.capture

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.media.ExifInterface
import android.os.Build
import android.view.HapticFeedbackConstants
import androidx.camera.core.CameraSelector
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageCapture
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.background
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.ScrollableTabRow
import androidx.compose.material3.Surface
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntSize
import com.comicgrader.app.telemetry.RetakeReason
import com.comicgrader.app.telemetry.ReviewOutcome
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.core.content.ContextCompat
import com.comicgrader.app.camera.Camera2CapabilityReader
import com.comicgrader.app.camera.CameraBindingScope
import com.comicgrader.app.camera.CaptureOrientationLock
import com.comicgrader.app.camera.applyCameraTargetRotation
import com.comicgrader.app.camera.currentDisplayRotation
import com.comicgrader.app.camera.findActivity
import com.comicgrader.app.detection.LuminanceQuadDetector
import com.comicgrader.app.detection.LuminanceDetectionSource
import com.comicgrader.app.detection.Archetype
import com.comicgrader.app.detection.GuideOverlayGeometry
import com.comicgrader.app.detection.Quad
import com.comicgrader.app.session.SlotCaptureState
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

// System-camera capture with shared slot/review controls. The retained CameraX
// helpers below support existing diagnostics/tests; the server still owns the
// authoritative post-capture quality gate.

@Composable
fun CaptureScreen(
    viewModel: CaptureViewModel,
    modifier: Modifier = Modifier,
    captureOutputDir: java.io.File? = null,
    onAccept: ((ReviewOutcome) -> Unit)? = null,
    visibleSlotIds: Set<String>? = null,
    // WO-G P1-2: production submit action. Invoked when the user presses the
    // Submit button that appears only in ReadyToSubmit; MainActivity wires
    // this to the session-truth coordinator path plus job-progress navigation.
    onSubmit: () -> Unit = {},
) {
    val uiState by viewModel.uiState.collectAsState()
    val context = LocalContext.current
    val view = androidx.compose.ui.platform.LocalView.current
    val activity = remember(context) { context.findActivity() }

    // Keep the picture guide stable while the user positions a book. Fold
    // posture still changes the available bounds, so Compose remeasures the
    // guide even though a sensor-driven 90-degree display flip is suppressed.
    DisposableEffect(activity) {
        val orientationLock = activity?.let(::CaptureOrientationLock)
        orientationLock?.lock()
        onDispose { orientationLock?.restore() }
    }

    // Keep orientation stable while retrying, but do not bind the camera or
    // ask permission behind an unusable capture shell.
    if (uiState.configStatus != CaptureConfigStatus.Ready) {
        CaptureConfigStatusContent(uiState.configStatus, viewModel::retryConfig, modifier)
        return
    }

    StockCaptureView(
        viewModel = viewModel,
        uiState = uiState,
        onSubmit = onSubmit,
        captureOutputDir = captureOutputDir,
        onAccept = onAccept ?: { outcome -> viewModel.acceptSelected(outcome); Unit },
        visibleSlotIds = visibleSlotIds,
        onCaptured = {
            // Haptic is the primary capture confirm (mobile/CLAUDE.md).
            val constant = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                HapticFeedbackConstants.CONFIRM
            } else {
                HapticFeedbackConstants.VIRTUAL_KEY
            }
            view.performHapticFeedback(constant)
        },
        modifier = modifier,
    )
}

/** One recoverable connection message; no raw exceptions or fabricated defaults. */
@Composable
internal fun CaptureConfigStatusContent(
    status: CaptureConfigStatus,
    onRetry: () -> Unit,
    modifier: Modifier = Modifier,
) {
    if (status == CaptureConfigStatus.Ready) return
    Surface(modifier = modifier.fillMaxSize()) {
        Column(
            modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp)
                .semantics { liveRegion = LiveRegionMode.Polite },
            verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            if (status == CaptureConfigStatus.Loading) {
                CircularProgressIndicator()
                Text("Loading capture settings…")
            } else {
                Text("Couldn’t load capture settings", style = MaterialTheme.typography.titleLarge)
                Text("Check your connection and try again. If Wi-Fi isn’t working, try cellular.")
                Text("Retry only reloads settings. It won’t submit photos or reset your scan.")
                Button(onClick = onRetry) { Text("Retry") }
            }
        }
    }
}

@Composable
private fun GrantedCaptureView(
    viewModel: CaptureViewModel,
    uiState: CaptureUiState,
    onSubmit: () -> Unit,
    onCaptured: () -> Unit,
    targetRotation: Int,
    captureOutputDir: java.io.File?,
    onAccept: (ReviewOutcome) -> Unit,
    visibleSlotIds: Set<String>?,
    modifier: Modifier = Modifier,
) {
    var overlaySize by remember { mutableStateOf(IntSize.Zero) }
    val selectedSlot = uiState.slots.firstOrNull { it.slot.id == uiState.selectedSlotId }
    val capturedPath = uiState.selectedSlotId?.let(uiState.filesBySlot::get)
    val reviewingCapturedStill =
        selectedSlot?.capture == SlotCaptureState.Captured && capturedPath != null
    val resolutionSelector = remember {
        ResolutionSelector.Builder()
            .setAspectRatioStrategy(AspectRatioStrategy.RATIO_4_3_FALLBACK_AUTO_STRATEGY)
            .build()
    }
    val imageCapture = remember(targetRotation) {
        ImageCapture.Builder()
            .setResolutionSelector(resolutionSelector)
            .build()
    }
    val luminanceDetector = remember { LuminanceQuadDetector() }
    val analysisExecutor = remember { java.util.concurrent.Executors.newSingleThreadExecutor() }
    val analysis = remember(viewModel, luminanceDetector, analysisExecutor, targetRotation) {
        ImageAnalysis.Builder()
            .setResolutionSelector(resolutionSelector)
            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
            .build().apply {
            setAnalyzer(
                analysisExecutor,
                { proxy ->
                    val startMs = System.currentTimeMillis()
                    val frameTimestampMs = proxy.imageInfo.timestamp / 1_000_000L
                    val detection = try {
                        val plane = proxy.planes.firstOrNull()
                            ?: throw IllegalStateException("ImageAnalysis frame has no Y plane")
                        luminanceDetector.detect(
                            width = proxy.width,
                            height = proxy.height,
                            yPlane = plane.buffer,
                            rowStride = plane.rowStride,
                            pixelStride = plane.pixelStride,
                            rotationDegrees = proxy.imageInfo.rotationDegrees,
                            connectSeparatedRegions =
                                viewModel.currentArchetype() == Archetype.CENTERFOLD,
                            archetype = viewModel.currentArchetype(),
                            targetWidth = overlaySize.width,
                            targetHeight = overlaySize.height,
                        )
                    } catch (_: Exception) {
                        null
                    } finally {
                        proxy.close()
                    }
                    val durationMs = (System.currentTimeMillis() - startMs).toDouble()
                    if (detection == null) {
                        viewModel.onDetectorUnavailable(durationMs)
                    } else {
                        viewModel.onFrame(
                            quad = detection.quad,
                            frameDurationMs = durationMs,
                            verticalFeatureOffsetRatio = detection.verticalFeatureOffsetRatio,
                            sourceWidth = detection.displayWidth,
                            sourceHeight = detection.displayHeight,
                            targetWidth = overlaySize.width,
                            targetHeight = overlaySize.height,
                            perspectiveReliable =
                                detection.source == LuminanceDetectionSource.GUIDE_EDGES ||
                                    viewModel.currentArchetype() == Archetype.CENTERFOLD,
                            candidateSource = detection.source,
                            gutterConfidence = detection.gutterConfidence,
                            frameTimestampMs = frameTimestampMs,
                        )
                    }
                },
            )
        }
    }
    DisposableEffect(analysis) {
        onDispose { analysis.clearAnalyzer() }
    }
    DisposableEffect(analysisExecutor) {
        onDispose { analysisExecutor.shutdown() }
    }
    Column(modifier = modifier.fillMaxSize()) {
        Box(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .onSizeChanged { overlaySize = it },
        ) {
            // WO-B: capture confirm haptic now rides the state transition (a slot
            // becoming Captured) because takePicture completes asynchronously.
            CapturedHapticEffect(uiState, onCaptured)
            if (reviewingCapturedStill) {
                CapturedStillReview(
                    path = capturedPath,
                    modifier = Modifier.fillMaxSize(),
                )
            } else {
                LiveCameraPreview(
                    viewModel, resolutionSelector, analysis, imageCapture, targetRotation,
                    captureOutputDir = captureOutputDir,
                    modifier = Modifier.fillMaxSize(),
                )
                selectedArchetype(uiState)?.let { archetype ->
                    CaptureGuideOverlay(
                        archetype = archetype,
                        modifier = Modifier.matchParentSize(),
                    )
                }
            }
            // WO-H P1-4: fail-closed plan selection. When no entitlement-aware
            // default exists on the wire, capture is HELD until the user picks
            // one of the SERVED plans explicitly.
            if (uiState.planSelectionRequired) {
                Surface(
                    modifier = Modifier
                        .align(Alignment.Center)
                        .padding(24.dp),
                    color = MaterialTheme.colorScheme.surface.copy(alpha = 0.94f),
                    contentColor = MaterialTheme.colorScheme.onSurface,
                    shape = RoundedCornerShape(24.dp),
                ) {
                    Column(
                        modifier = Modifier.padding(24.dp),
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                    ) {
                        Text("Choose a scan plan to start capturing.")
                        if (uiState.selectablePlans.isEmpty()) {
                            Text(
                                "No capture plan is currently available. Refresh settings or try again later.",
                            )
                        } else {
                            uiState.selectablePlans.forEach { plan ->
                                Button(onClick = { viewModel.selectPlan(plan.name) }) {
                                    Text(plan.name)
                                }
                            }
                        }
                    }
                }
            }
        }
        CaptureContent(
            uiState = uiState,
            guideText = guideWithUprightLine(viewModel.guideForSelected(), uiState.selectedSlotId, com.comicgrader.app.BuildConfig.CAPTURE_UPRIGHT_GUIDE),
            onSlotSelected = viewModel::selectSlot,
            onShutter = { viewModel.captureSelected() },
            onReject = viewModel::rejectSelected,
            onAccept = onAccept,
            onSubmit = onSubmit,
            visibleSlotIds = visibleSlotIds,
            modifier = Modifier.heightIn(min = 200.dp),
        )
    }
}

@Composable
private fun LiveCameraPreview(
    viewModel: CaptureViewModel,
    resolutionSelector: ResolutionSelector,
    analysis: ImageAnalysis,
    imageCapture: ImageCapture,
    targetRotation: Int,
    captureOutputDir: java.io.File?,
    modifier: Modifier = Modifier,
) {
    val lifecycleOwner = LocalLifecycleOwner.current
    val context = LocalContext.current
    val binding = remember { CameraBindingScope() }
    val stillCapturer = remember(context, imageCapture) {
        com.comicgrader.app.camera.CameraXStillCapturer(context, imageCapture)
    }
    val effectiveCaptureOutputDir = remember(context, captureOutputDir) {
        captureOutputDir ?: java.io.File(context.filesDir, "captures")
    }
    DisposableEffect(binding) { onDispose { binding.dispose() } }
    DisposableEffect(viewModel, stillCapturer) {
        onDispose { viewModel.detachStillCapture(stillCapturer) }
    }
    AndroidView(
        modifier = modifier,
        factory = { ctx ->
            PreviewView(ctx).also { previewView ->
                // TextureView participates in the view hierarchy during fold /
                // display transitions; the old SurfaceView could remain black
                // on the inner display while ImageAnalysis kept receiving frames.
                previewView.implementationMode = PreviewView.ImplementationMode.COMPATIBLE
                previewView.scaleType = PreviewView.ScaleType.FIT_CENTER
                val preview = Preview.Builder().setResolutionSelector(resolutionSelector)
                    .build().also { it.setSurfaceProvider(previewView.surfaceProvider) }
                val future = ProcessCameraProvider.getInstance(ctx)
                var provider: ProcessCameraProvider? = null
                future.addListener({
                    try {
                        binding.bind(
                            onRelease = { provider?.unbind(preview, imageCapture, analysis) },
                        ) {
                            val cameraProvider = future.get().also { provider = it }
                            applyCameraTargetRotation(targetRotation, preview, analysis, imageCapture)
                            cameraProvider.bindToLifecycle(
                                lifecycleOwner, CameraSelector.DEFAULT_BACK_CAMERA,
                                preview, imageCapture, analysis,
                            )
                            viewModel.attachStillCapture(stillCapturer, effectiveCaptureOutputDir)
                            reportCameraFeatures(ctx, viewModel)
                        }
                    } catch (e: Exception) {
                        viewModel.onCameraBindingFailed(
                            stillCapturer,
                            e.message ?: "camera binding failed",
                        )
                    }
                }, ContextCompat.getMainExecutor(ctx))
            }
        },
        onRelease = { binding.dispose() },
    )
}

/** Displays the exact saved JPEG, corrected using its EXIF orientation. */
@Composable
fun CapturedStillReview(
    path: String,
    modifier: Modifier = Modifier,
) {
    val bitmap by produceState<Bitmap?>(initialValue = null, path) {
        value = withContext(Dispatchers.IO) { loadCapturedBitmap(path) }
    }
    Box(
        modifier = modifier
            .background(Color.Black)
            .semantics { contentDescription = "Captured photo review" },
        contentAlignment = Alignment.Center,
    ) {
        bitmap?.let {
            Image(
                bitmap = it.asImageBitmap(),
                contentDescription = "Captured comic photo",
                contentScale = ContentScale.Fit,
                modifier = Modifier.fillMaxSize(),
            )
        } ?: Text(
            "Loading captured photo…",
            color = Color.White,
        )
    }
}

private data class ThumbnailLoad(val bitmap: Bitmap? = null, val complete: Boolean = false)

/** A display-only decode of the immutable selected file; never rewrites JPEG/EXIF. */
@Composable
internal fun SelectedPhotoThumbnail(
    path: String?,
    label: String,
    modifier: Modifier = Modifier,
    decode: (String) -> Bitmap? = { loadCapturedBitmap(it, maxDimension = 128) },
) {
    // produceState keys restart its producer but retain the previous value. A
    // composition key resets that value immediately when a retake changes path.
    key(path) {
        val image by produceState(initialValue = ThumbnailLoad(), path) {
            val decoded = if (path == null) null else withContext(Dispatchers.IO) {
                try {
                    // The power-of-two decoder retains fewer than 256 pixels
                    // on either side for this 48dp thumbnail (under 256 KiB).
                    decode(path)
                } catch (_: Exception) {
                    null
                }
            }
            value = ThumbnailLoad(decoded, complete = true)
        }
        Box(
            modifier = modifier.background(MaterialTheme.colorScheme.surfaceVariant),
            contentAlignment = Alignment.Center,
        ) {
            val bitmap = image.bitmap
            if (bitmap != null) {
                Image(
                    bitmap = bitmap.asImageBitmap(),
                    contentDescription = "$label photo",
                    contentScale = ContentScale.Fit,
                    modifier = Modifier.fillMaxSize(),
                )
            } else {
                Text(
                    if (image.complete) "—" else "…",
                    modifier = Modifier.semantics {
                        contentDescription = if (image.complete) "$label photo unavailable" else "$label photo loading"
                    },
                )
            }
        }
    }
}

/** Sampled decode avoids retaining a full 12 MP bitmap just for screen review. */
internal fun loadCapturedBitmap(path: String, maxDimension: Int = 2048): Bitmap? {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeFile(path, bounds)
    if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
    var sampleSize = 1
    while (maxOf(bounds.outWidth, bounds.outHeight) / (sampleSize * 2) >= maxDimension) {
        sampleSize *= 2
    }
    val source = BitmapFactory.decodeFile(
        path,
        BitmapFactory.Options().apply { inSampleSize = sampleSize },
    ) ?: return null
    val orientation = runCatching {
        ExifInterface(path).getAttributeInt(
            ExifInterface.TAG_ORIENTATION,
            ExifInterface.ORIENTATION_NORMAL,
        )
    }.getOrDefault(ExifInterface.ORIENTATION_NORMAL)
    val matrix = Matrix().apply {
        when (orientation) {
            ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> setScale(-1f, 1f)
            ExifInterface.ORIENTATION_ROTATE_180 -> setRotate(180f)
            ExifInterface.ORIENTATION_FLIP_VERTICAL -> setScale(1f, -1f)
            ExifInterface.ORIENTATION_TRANSPOSE -> {
                setRotate(90f)
                postScale(-1f, 1f)
            }
            ExifInterface.ORIENTATION_ROTATE_90 -> setRotate(90f)
            ExifInterface.ORIENTATION_TRANSVERSE -> {
                setRotate(-90f)
                postScale(-1f, 1f)
            }
            ExifInterface.ORIENTATION_ROTATE_270 -> setRotate(-90f)
        }
    }
    if (matrix.isIdentity) return source
    val oriented = Bitmap.createBitmap(source, 0, 0, source.width, source.height, matrix, true)
    if (oriented !== source) source.recycle()
    return oriented
}

internal fun selectedArchetype(uiState: CaptureUiState): Archetype? =
    when (
        uiState.slots.firstOrNull { it.slot.id == uiState.selectedSlotId }
            ?.slot?.archetype?.lowercase()
    ) {
        "flat" -> Archetype.FLAT
        "angled" -> Archetype.ANGLED
        "centerfold" -> Archetype.CENTERFOLD
        else -> null
    }

/**
 * Non-interactive framing overlay over PreviewView. The fixed target and
 * centerfold gutter use the FIT_CENTER viewport of the complete camera image
 * (there is no crop step).
 * This fixed reference never follows detected corners or angle readiness;
 * the user chooses the framing and explicitly presses Capture.
 */
@Composable
fun CaptureGuideOverlay(
    archetype: Archetype,
    modifier: Modifier = Modifier,
    spineSide: String? = null,
) {
    val targetColor = Color.White.copy(alpha = 0.70f)
    Canvas(
        modifier = modifier
            .fillMaxSize()
            .semantics {
                contentDescription = "${archetype.name.lowercase()} framing guide" +
                    if (spineSide != null && archetype != Archetype.CENTERFOLD) "; SPINE on the $spineSide edge" else ""
            },
    ) {
        drawCaptureGuide(archetype, spineSide, targetColor)
    }
}

/** A sideways back-flat example has its spine along the long top edge. */
internal fun instructionGuideQuad(archetype: Archetype, width: Double, height: Double, spineSide: String?): Quad {
    if (archetype != Archetype.FLAT || spineSide != "top") {
        return GuideOverlayGeometry.targetQuad(archetype, width, height)
    }
    val portrait = GuideOverlayGeometry.targetQuad(archetype, height, width)
    fun rotate(point: com.comicgrader.app.detection.Pt) = com.comicgrader.app.detection.Pt(width - point.y, point.x)
    return Quad(listOf(rotate(portrait.bottomLeft), rotate(portrait.topLeft),
        rotate(portrait.topRight), rotate(portrait.bottomRight)))
}

internal fun androidx.compose.ui.graphics.drawscope.DrawScope.drawCaptureGuide(
    archetype: Archetype,
    spineSide: String?,
    targetColor: Color = Color.White.copy(alpha = 0.70f),
) {
        if (size.width <= 0f || size.height <= 0f) return
        fun drawQuad(quad: Quad, color: Color, stroke: Stroke) {
            val path = Path().apply {
                moveTo(quad.topLeft.x.toFloat(), quad.topLeft.y.toFloat())
                lineTo(quad.topRight.x.toFloat(), quad.topRight.y.toFloat())
                lineTo(quad.bottomRight.x.toFloat(), quad.bottomRight.y.toFloat())
                lineTo(quad.bottomLeft.x.toFloat(), quad.bottomLeft.y.toFloat())
                close()
            }
            drawPath(path, color = color, style = stroke)
        }

        val target = instructionGuideQuad(archetype, size.width.toDouble(), size.height.toDouble(), spineSide)
        drawQuad(
            target,
            targetColor,
            Stroke(
                width = 3f,
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(18f, 12f)),
            ),
        )
        if (spineSide != null && archetype != Archetype.CENTERFOLD) {
            val right = spineSide == "right"
            val bottomEdge = spineSide == "bottom"
            val topEdge = spineSide == "top"
            val horizontal = bottomEdge || topEdge
            val top = if (bottomEdge) target.bottomLeft else if (topEdge) target.topLeft else if (right) target.topRight else target.topLeft
            val bottom = if (bottomEdge) target.bottomRight else if (topEdge) target.topRight else if (right) target.bottomRight else target.bottomLeft
            val x = ((top.x + bottom.x) / 2).toFloat()
            val y = ((top.y + bottom.y) / 2).toFloat()
            drawLine(Color(0xFFFFD166), Offset(top.x.toFloat(), top.y.toFloat()),
                Offset(bottom.x.toFloat(), bottom.y.toFloat()), strokeWidth = 4.dp.toPx())
            val paint = android.graphics.Paint(android.graphics.Paint.ANTI_ALIAS_FLAG).apply {
                color = android.graphics.Color.WHITE; textSize = 15.dp.toPx()
                textAlign = android.graphics.Paint.Align.CENTER; isFakeBoldText = true
            }
            drawContext.canvas.nativeCanvas.apply {
                save(); rotate(if (horizontal) 0f else if (right) 90f else -90f, x, y)
                drawText("SPINE", x, if (topEdge) y + 22.dp.toPx() else y - 8.dp.toPx(), paint); restore()
            }
        }
        if (archetype == Archetype.CENTERFOLD) {
            GuideOverlayGeometry.horizontalFeatureLine(target, 0.0)?.let { line ->
                drawLine(
                    color = targetColor,
                    start = Offset(line.start.x.toFloat(), line.start.y.toFloat()),
                    end = Offset(line.end.x.toFloat(), line.end.y.toFloat()),
                    strokeWidth = 3f,
                    pathEffect = PathEffect.dashPathEffect(floatArrayOf(12f, 10f)),
                )
            }
        }
}

/**
 * WO-B capability wiring: feature-detects the back camera at bind time via
 * the existing [Camera2CapabilityReader] and reports into UI state. Missing
 * manual exposure or focus lock degrades to an informational chip only.
 */
private fun reportCameraFeatures(context: android.content.Context, viewModel: CaptureViewModel) {
    try {
        val manager =
            context.getSystemService(android.content.Context.CAMERA_SERVICE) as
                android.hardware.camera2.CameraManager
        val backId = manager.cameraIdList.firstOrNull { id ->
            manager.getCameraCharacteristics(id).get(
                android.hardware.camera2.CameraCharacteristics.LENS_FACING,
            ) == android.hardware.camera2.CameraMetadata.LENS_FACING_BACK
        } ?: return
        val reader = Camera2CapabilityReader()
        viewModel.onCameraFeatures(reader.read(backId, manager.getCameraCharacteristics(backId)))
    } catch (_: Exception) {
        // No camera characteristics readable: leave features unknown; the
        // chip simply does not render.
        viewModel.onCameraFeatures(null)
    }
}

// Fires exactly on a captured-count increase (async capture completion).
@Composable
internal fun CapturedHapticEffect(
    uiState: CaptureUiState,
    onCaptured: () -> Unit,
) {
    val capturedCount = uiState.slots.count {
        it.capture == SlotCaptureState.Captured || it.capture == SlotCaptureState.Accepted
    }
    var previous by remember { mutableStateOf(0) }
    LaunchedEffect(capturedCount) {
        if (capturedCount > previous) onCaptured()
        previous = capturedCount
    }
}

// Hardware-free content of the capture screen: slot tabs from the effective
// plan, guide text, advisory framing, and the thumbnail strip of
// captured slots. Compose tests target this directly.

@Composable
fun CaptureContent(
    uiState: CaptureUiState,
    guideText: String?,
    onSlotSelected: (String) -> Unit,
    onShutter: () -> Unit,
    onReject: (RetakeReason) -> Unit = {},
    // WO-G P1-2: completion actions. Accept passes the selected captured slot
    // (wired to viewModel.acceptSelected()); Submit appears only when the
    // session is ReadyToSubmit and hands off to the coordinator path.
    onAccept: (ReviewOutcome) -> Unit = {},
    onSubmit: () -> Unit = {},
    visibleSlotIds: Set<String>? = null,
    modifier: Modifier = Modifier,
    suppliedPhotos: Boolean = false,
) {
    val shownSlots = uiState.slots.filter { visibleSlotIds == null || it.slot.id in visibleSlotIds }
    val selectedSlot = shownSlots.firstOrNull { it.slot.id == uiState.selectedSlotId }
    val reviewingCapturedStill = selectedSlot?.capture == SlotCaptureState.Captured
    val slotNavigationLocked =
        uiState.captureInFlight || uiState.slots.any { it.capture == SlotCaptureState.Captured }
    Surface(
        modifier = modifier
            .fillMaxWidth(),
        color = MaterialTheme.colorScheme.surface.copy(alpha = 0.92f),
        contentColor = MaterialTheme.colorScheme.onSurface,
    ) {
        Column(modifier = Modifier.fillMaxWidth()) {
            if (shownSlots.isNotEmpty()) {
                // Retakes display a subset of the plan; the indicator indexes rendered tabs.
                val selected = shownSlots.indexOfFirst { it.slot.id == uiState.selectedSlotId }
                ScrollableTabRow(
                    selectedTabIndex = selected.coerceAtLeast(0),
                    edgePadding = 8.dp,
                ) {
                    shownSlots.forEach { slot ->
                        val label = slot.slot.id +
                            when {
                                slot.capture == SlotCaptureState.Empty -> ""
                                suppliedPhotos && slot.capture == SlotCaptureState.Captured -> " review"
                                else -> " ok"
                            }
                        Tab(
                            selected = slot.slot.id == uiState.selectedSlotId,
                            enabled = !slotNavigationLocked,
                            onClick = { onSlotSelected(slot.slot.id) },
                            text = {
                                Text(
                                    label,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            },
                        )
                    }
                }
            }
            if (reviewingCapturedStill) {
                Text(
                    if (suppliedPhotos) "Review selected photo" else "Review captured photo",
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 16.dp, vertical = 8.dp),
                )
            } else guideText?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.surface.copy(alpha = 0.7f))
                    .padding(horizontal = 16.dp, vertical = 8.dp),
            )
        }
        // WO-G P1-4: detector-unavailable is a designed state. This banner
        // explains WHY framing guidance is absent; the shutter below stays
        // enabled as manual only.
        if (!suppliedPhotos && !reviewingCapturedStill && !uiState.detectorAvailable) {
            Text(
                com.comicgrader.app.detection.FramingEngine.DETECTOR_MESSAGE,
                style = MaterialTheme.typography.labelMedium,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.secondaryContainer)
                    .padding(horizontal = 16.dp, vertical = 8.dp),
            )
        }
        // Capability floor banner (android/CLAUDE.md): explains reduced
        // guidance and that the shutter is manual only.
        if (!reviewingCapturedStill && uiState.capabilityFloorActive) {
            Text(
                "Guidance is running slowly on this device. Line up the comic as best you can and use the shutter manually.",
                style = MaterialTheme.typography.labelMedium,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.errorContainer)
                    .padding(horizontal = 16.dp, vertical = 8.dp),
            )
        }
        // WO-B: informational degrade chip from Camera2 feature detection
        // (android/CLAUDE.md: feature-detect and degrade). Never blocks flow.
        val features = uiState.cameraFeatures
        if (features != null && (!features.manualExposureAvailable || !features.focusLockAvailable)) {
            Text(
                "This camera does not support " +
                    listOfNotNull(
                        if (features.manualExposureAvailable) null else "manual exposure",
                        if (features.focusLockAvailable) null else "focus lock",
                    ).joinToString(" or ") +
                    ". Capture still works without them.",
                style = MaterialTheme.typography.labelMedium,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.surfaceVariant)
                    .padding(horizontal = 16.dp, vertical = 8.dp),
            )
        }
        // WO-B: typed capture failure. Never a silent success; retry is just
        // another shutter press and session state was left clean.
        uiState.captureError?.let { error ->
            Text(
                when (error) {
                    is CaptureError.StillFailed ->
                        if (suppliedPhotos) "Photo selection failed (${error.message}). Select photo to retry."
                        else "Capture failed (${error.message}). Press Capture to retry."
                    is CaptureError.SessionRejected ->
                        if (suppliedPhotos) "Could not save photo to this view (${error.message}). Select photo to retry."
                        else "Could not bind photo to slot (${error.message}). Press Capture to retry."
                    is CaptureError.RecoveryBlocked ->
                        "Capture recovery is paused (${error.message})"
                },
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 4.dp),
            )
        }
        // Framing measurements remain diagnostic telemetry. Dynamic angle,
        // Ready and Locking messages used to resize this footer on every
        // transition, changing the FIT_CENTER preview scale while focusing.
        // Manual capture has no alignment prerequisite and needs no such UI.
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            uiState.slots
                .filter { it.capture != SlotCaptureState.Empty }
                .forEach { slot ->
                    SelectedPhotoThumbnail(
                        path = uiState.filesBySlot[slot.slot.id],
                        label = slot.slot.id.replace('_', ' '),
                        modifier = Modifier.size(48.dp),
                    )
                }
        }
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(vertical = 16.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.CenterHorizontally),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            // WO-G P1-2: Accept action for the selected captured slot. Visible
            // whenever the selected slot holds a Captured (not yet accepted)
            // still; disabled otherwise so the affordance never lies.
            if (reviewingCapturedStill) {
                OutlinedButton(
                    enabled = !uiState.captureInFlight && !uiState.recoveryBlocked,
                    onClick = { onReject(RetakeReason.OTHER_UNSPECIFIED) },
                ) { Text("Retake") }
                if (!suppliedPhotos) OutlinedButton(
                    enabled = !uiState.captureInFlight && !uiState.recoveryBlocked,
                    onClick = { onReject(RetakeReason.EDGE_CLIPPED) },
                ) { Text("Retake: edge") }
                Button(
                    enabled = !uiState.captureInFlight && !uiState.recoveryBlocked,
                    onClick = { onAccept(ReviewOutcome.ACCEPTED_COMPLETE) },
                ) {
                    Text(if (suppliedPhotos) "Accept" else "Accept complete")
                }
            } else if (suppliedPhotos && selectedSlot?.capture == SlotCaptureState.Accepted) {
                Button(enabled = false, onClick = {}) { Text("Accepted") }
            } else {
                Button(enabled = uiState.shutterEnabled, onClick = onShutter) {
                    Text(if (suppliedPhotos) "Select photo" else if (uiState.shutterEnabled) "Capture" else "Not ready")
                }
            }
        }
            // WO-G P1-2: the completion action out of capture. Appears ONLY when
            // the session state machine reports ReadyToSubmit.
            if (uiState.readyToSubmit) {
                Button(
                    onClick = onSubmit,
                    modifier = Modifier
                        .align(Alignment.CenterHorizontally)
                        .padding(bottom = 16.dp),
                ) {
                    Text("Submit scan")
                }
            }
        }
    }
}
