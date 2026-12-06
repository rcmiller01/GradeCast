package com.comicgrader.app.detection

import kotlin.math.min

/** One detector frame in the rotated coordinate space shown to the user. */
data class LiveGuideFrame(
    val sourceWidth: Int,
    val sourceHeight: Int,
    val quad: Quad,
    val verticalFeatureOffsetRatio: Double? = null,
) {
    init {
        require(sourceWidth > 0 && sourceHeight > 0) { "guide source dimensions must be positive" }
    }
}

data class GuideLine(val start: Pt, val end: Pt)

/** The complete camera image visible in the preview's FIT_CENTER viewport. */
data class GuideViewportBounds(
    val left: Double,
    val top: Double,
    val right: Double,
    val bottom: Double,
) {
    val width: Double get() = right - left
    val height: Double get() = bottom - top
}

/** Numeric evidence behind the target-registration Ready gate. */
data class TargetRegistrationEvidence(
    val centerInside: Boolean,
    val widthRatio: Double,
    val heightRatio: Double,
    val axisScaleMismatch: Double,
    val centerOffsetXRatio: Double,
    val centerOffsetYRatio: Double,
    val maximumCornerErrorRatio: Double,
    val aligned: Boolean,
)

/** Pure coordinate math for the Compose overlay drawn over PreviewView. */
object GuideOverlayGeometry {

    /**
     * Maps the complete rotated analysis frame into PreviewView's explicit
     * FIT_CENTER scale type. Unlike the former center-crop mapping, this keeps
     * the on-screen guide honest about how much background the saved JPEG
     * contains.
     */
    fun mapFitCenter(frame: LiveGuideFrame, targetWidth: Double, targetHeight: Double): Quad {
        require(targetWidth > 0.0 && targetHeight > 0.0) {
            "guide target dimensions must be positive"
        }
        val scale = min(
            targetWidth / frame.sourceWidth,
            targetHeight / frame.sourceHeight,
        )
        val offsetX = (targetWidth - frame.sourceWidth * scale) / 2.0
        val offsetY = (targetHeight - frame.sourceHeight * scale) / 2.0
        return Quad(
            frame.quad.corners.map { point ->
                Pt(
                    x = point.x * scale + offsetX,
                    y = point.y * scale + offsetY,
                )
            },
        )
    }

    /**
     * Maps the visible target back into the rotated ImageAnalysis coordinate
     * space. The live detector uses this to search for continuous cover edges
     * near the guide instead of mistaking high-contrast cover artwork for the
     * book boundary.
     */
    fun targetInSource(
        archetype: Archetype,
        sourceWidth: Int,
        sourceHeight: Int,
        targetWidth: Int,
        targetHeight: Int,
    ): Quad {
        require(sourceWidth > 0 && sourceHeight > 0) { "guide source dimensions must be positive" }
        require(targetWidth > 0 && targetHeight > 0) { "guide target dimensions must be positive" }
        val scale = min(
            targetWidth.toDouble() / sourceWidth,
            targetHeight.toDouble() / sourceHeight,
        )
        val offsetX = (targetWidth - sourceWidth * scale) / 2.0
        val offsetY = (targetHeight - sourceHeight * scale) / 2.0
        return Quad(
            targetQuad(archetype, targetWidth.toDouble(), targetHeight.toDouble())
                .corners
                .map { point ->
                    Pt(
                        x = (point.x - offsetX) / scale,
                        y = (point.y - offsetY) / scale,
                    )
                },
        )
    }

    /**
     * Advisory alignment signal. The detected cover registers with the visible
     * guide through centering, scale, and corner-fit checks. Ready and its
     * telemetry remain useful coaching evidence but never fire or gate the
     * manual shutter.
     */
    fun isAlignedWithTarget(
        archetype: Archetype,
        frame: LiveGuideFrame,
        targetWidth: Double,
        targetHeight: Double,
    ): Boolean = targetRegistrationEvidence(archetype, frame, targetWidth, targetHeight).aligned

    /**
     * Returns the complete registration evidence even when the frame fails.
     * Debug capture telemetry uses these values to distinguish size, centering,
     * and corner-fit failures without changing the production gate.
     */
    fun targetRegistrationEvidence(
        archetype: Archetype,
        frame: LiveGuideFrame,
        targetWidth: Double,
        targetHeight: Double,
    ): TargetRegistrationEvidence {
        val mapped = mapFitCenter(frame, targetWidth, targetHeight)
        val target = targetQuad(archetype, targetWidth, targetHeight)
        val center = Pt(
            x = mapped.corners.sumOf { it.x } / mapped.corners.size,
            y = mapped.corners.sumOf { it.y } / mapped.corners.size,
        )
        val centerInside = target.contains(center)

        val widthRatio = mapped.meanWidth() / target.meanWidth()
        val heightRatio = mapped.height() / target.height()
        val axisScaleMismatch = kotlin.math.abs(widthRatio - heightRatio)

        val targetCenter = Pt(
            x = target.corners.sumOf { it.x } / target.corners.size,
            y = target.corners.sumOf { it.y } / target.corners.size,
        )
        val centerOffsetXRatio = kotlin.math.abs(center.x - targetCenter.x) / target.meanWidth()
        val centerOffsetYRatio = kotlin.math.abs(center.y - targetCenter.y) / target.height()

        val uniformScale = (widthRatio + heightRatio) / 2.0
        val maximumCornerOffset = if (archetype == Archetype.FLAT) {
            MAX_FLAT_CORNER_OFFSET
        } else {
            MAX_CORNER_OFFSET
        }
        val maximumCornerErrorRatio = mapped.corners.zip(target.corners).maxOf { (actual, targetCorner) ->
            val expected = Pt(
                x = targetCenter.x + (targetCorner.x - targetCenter.x) * uniformScale,
                y = targetCenter.y + (targetCorner.y - targetCenter.y) * uniformScale,
            )
            maxOf(
                kotlin.math.abs(actual.x - expected.x) / target.meanWidth(),
                kotlin.math.abs(actual.y - expected.y) / target.height(),
            )
        }
        val aligned = centerInside &&
            widthRatio in MIN_TARGET_FILL_RATIO..MAX_TARGET_FILL_RATIO &&
            heightRatio in MIN_TARGET_FILL_RATIO..MAX_TARGET_FILL_RATIO &&
            axisScaleMismatch <= MAX_AXIS_SCALE_MISMATCH &&
            centerOffsetXRatio <= MAX_CENTER_OFFSET &&
            centerOffsetYRatio <= MAX_CENTER_OFFSET &&
            maximumCornerErrorRatio <= maximumCornerOffset
        return TargetRegistrationEvidence(
            centerInside = centerInside,
            widthRatio = widthRatio,
            heightRatio = heightRatio,
            axisScaleMismatch = axisScaleMismatch,
            centerOffsetXRatio = centerOffsetXRatio,
            centerOffsetYRatio = centerOffsetYRatio,
            maximumCornerErrorRatio = maximumCornerErrorRatio,
            aligned = aligned,
        )
    }

    /** Converts the rotated centerfold's normalized vertical offset into a horizontal seam. */
    fun horizontalFeatureLine(quad: Quad, offsetRatio: Double?): GuideLine? {
        if (offsetRatio == null) return null
        val fraction = ((offsetRatio.coerceIn(-1.0, 1.0) + 1.0) / 2.0)
        return GuideLine(
            start = lerp(quad.topLeft, quad.bottomLeft, fraction),
            end = lerp(quad.topRight, quad.bottomRight, fraction),
        )
    }

    /** Stable visual target; slot membership and archetype still come from the server. */
    fun targetQuad(archetype: Archetype, width: Double, height: Double): Quad {
        require(width > 0.0 && height > 0.0) { "guide dimensions must be positive" }
        val preview = visibleCameraBounds(width, height)
        val centerX = (preview.left + preview.right) / 2.0
        // Size the guide against the complete 4:3 camera image visible inside
        // FIT_CENTER, not against the phone screen. The same proportions then
        // map to the saved JPEG in both folded and unfolded postures.
        fun bounds(
            maxWidthRatio: Double,
            maxHeightRatio: Double,
            aspectRatio: Double,
            centerYRatio: Double,
        ): QuadBounds {
            val targetWidth = min(
                preview.width * maxWidthRatio,
                preview.height * maxHeightRatio * aspectRatio,
            )
            val targetHeight = targetWidth / aspectRatio
            val centerY = preview.top + preview.height * centerYRatio
            return QuadBounds(
                left = centerX - targetWidth / 2.0,
                top = centerY - targetHeight / 2.0,
                right = centerX + targetWidth / 2.0,
                bottom = centerY + targetHeight / 2.0,
            )
        }
        val flatTarget = bounds(
            // The 94% height is the initial planning target for the complete
            // visible camera image. The width cap leaves a deliberate side
            // border while still allowing the height target to be reached for
            // the normal comic-cover aspect ratio.
            maxWidthRatio = 0.82,
            maxHeightRatio = FLAT_MAX_HEIGHT_RATIO,
            aspectRatio = COMIC_COVER_ASPECT_RATIO,
            centerYRatio = 0.48,
        )
        return when (archetype) {
            Archetype.FLAT -> flatTarget.asQuad()

            Archetype.ANGLED -> {
                if (width <= height) {
                    // Portrait UI: the left spine is the long near edge. The
                    // right fore-edge is shorter, so top and bottom converge.
                    val targetWidth = preview.width * ANGLED_DEPTH_RATIO
                    val leftHeight = preview.height * ANGLED_NEAR_EDGE_RATIO
                    val rightHeight = leftHeight * ANGLED_FAR_TO_NEAR_RATIO
                    val angledCenterX = centerX + preview.width * ANGLED_CENTER_X_OFFSET_RATIO
                    val centerY = preview.top + preview.height * ANGLED_CENTER_Y_RATIO
                    val target = QuadBounds(
                        left = angledCenterX - targetWidth / 2.0,
                        top = centerY - leftHeight / 2.0,
                        right = angledCenterX + targetWidth / 2.0,
                        bottom = centerY + leftHeight / 2.0,
                    )
                    val rightInset = (leftHeight - rightHeight) / 2.0
                    Quad(
                        listOf(
                            Pt(target.left, target.top),
                            Pt(target.right, target.top + rightInset),
                            Pt(target.right, target.bottom - rightInset),
                            Pt(target.left, target.bottom),
                        ),
                    )
                } else {
                    // Landscape UI is the same physical shot rotated with the
                    // preview: the near spine becomes the long bottom edge.
                    val bottomWidth = preview.width * ANGLED_NEAR_EDGE_RATIO
                    val topWidth = bottomWidth * ANGLED_FAR_TO_NEAR_RATIO
                    val targetHeight = preview.height * ANGLED_DEPTH_RATIO
                    val centerY = preview.top + preview.height / 2.0
                    val target = QuadBounds(
                        left = centerX - bottomWidth / 2.0,
                        top = centerY - targetHeight / 2.0,
                        right = centerX + bottomWidth / 2.0,
                        bottom = centerY + targetHeight / 2.0,
                    )
                    val topInset = (bottomWidth - topWidth) / 2.0
                    Quad(
                        listOf(
                            Pt(target.left + topInset, target.top),
                            Pt(target.right - topInset, target.top),
                            Pt(target.right, target.bottom),
                            Pt(target.left, target.bottom),
                        ),
                    )
                }
            }

            Archetype.CENTERFOLD -> bounds(
                // Keep the UI in the same portrait orientation as the other
                // slots, but rotate the open-spread guide. The user can turn
                // the phone for this shot while the locked UI and full sensor
                // height give the centerfold substantially more pixels.
                maxWidthRatio = 0.96,
                maxHeightRatio = 0.94,
                aspectRatio = 1.0 / OPEN_CENTERFOLD_ASPECT_RATIO,
                centerYRatio = 0.50,
            ).asQuad()
        }
    }

    private data class QuadBounds(
        val left: Double,
        val top: Double,
        val right: Double,
        val bottom: Double,
    ) {
        val width: Double get() = right - left
        val height: Double get() = bottom - top

        fun asQuad(): Quad = Quad(
            listOf(
                Pt(left, top),
                Pt(right, top),
                Pt(right, bottom),
                Pt(left, bottom),
            ),
        )
    }

    /**
     * Bounds of the complete 4:3 camera image inside a FIT_CENTER viewport.
     *
     * Keeping this transform explicit prevents guide dimensions from being
     * tuned against the phone display (or a hypothetical crop) instead of the
     * native JPEG's complete visible image.
     */
    fun visibleCameraBounds(width: Double, height: Double): GuideViewportBounds {
        require(width > 0.0 && height > 0.0) { "guide dimensions must be positive" }
        val sourceAspect = if (width <= height) {
            PORTRAIT_CAMERA_ASPECT_RATIO
        } else {
            1.0 / PORTRAIT_CAMERA_ASPECT_RATIO
        }
        val containerAspect = width / height
        val previewWidth: Double
        val previewHeight: Double
        if (containerAspect > sourceAspect) {
            previewHeight = height
            previewWidth = height * sourceAspect
        } else {
            previewWidth = width
            previewHeight = width / sourceAspect
        }
        val left = (width - previewWidth) / 2.0
        val top = (height - previewHeight) / 2.0
        return GuideViewportBounds(left, top, left + previewWidth, top + previewHeight)
    }

    private const val PORTRAIT_CAMERA_ASPECT_RATIO = 3.0 / 4.0
    private const val COMIC_COVER_ASPECT_RATIO = 0.65
    private const val OPEN_CENTERFOLD_ASPECT_RATIO = 1.30
    private const val FLAT_MAX_HEIGHT_RATIO = 0.94
    private const val ANGLED_NEAR_EDGE_RATIO = 0.94
    private const val ANGLED_DEPTH_RATIO = 0.64
    private const val ANGLED_FAR_TO_NEAR_RATIO = 2.0 / 3.0
    private const val ANGLED_CENTER_X_OFFSET_RATIO = 0.042
    private const val ANGLED_CENTER_Y_RATIO = 0.484

    private fun lerp(a: Pt, b: Pt, fraction: Double): Pt =
        Pt(
            x = a.x + (b.x - a.x) * fraction,
            y = a.y + (b.y - a.y) * fraction,
        )

    private fun Quad.contains(point: Pt): Boolean {
        var direction = 0
        corners.indices.forEach { index ->
            val start = corners[index]
            val end = corners[(index + 1) % corners.size]
            val cross =
                (end.x - start.x) * (point.y - start.y) -
                    (end.y - start.y) * (point.x - start.x)
            if (kotlin.math.abs(cross) > 0.001) {
                val currentDirection = if (cross > 0.0) 1 else -1
                if (direction == 0) {
                    direction = currentDirection
                } else if (direction != currentDirection) {
                    return false
                }
            }
        }
        return true
    }

    // This is advisory alignment, not a tracing exercise. Real comics, bags,
    // and guided-edge quantization vary enough that exact guide registration
    // would make manual acquisition frustrating. These bounds still keep the
    // Ready signal from endorsing a small or displaced candidate.
    private const val MIN_TARGET_FILL_RATIO = 0.76
    private const val MAX_TARGET_FILL_RATIO = 1.14
    private const val MAX_AXIS_SCALE_MISMATCH = 0.18
    private const val MAX_CENTER_OFFSET = 0.08
    private const val MAX_CORNER_OFFSET = 0.10
    private const val MAX_FLAT_CORNER_OFFSET = 0.12
}
