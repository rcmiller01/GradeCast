package com.comicgrader.app.detection

import java.nio.ByteBuffer
import kotlin.math.abs
import kotlin.math.roundToInt

/** Result of the cheap live-frame detector used by CameraX analysis. */
enum class LuminanceDetectionSource { GUIDE_EDGES, COMPONENT }

data class LuminanceDetection(
    val quad: Quad?,
    /** Centerfold seam offset; vertical position when the spread guide is rotated. */
    val verticalFeatureOffsetRatio: Double? = null,
    /** Rotated analysis dimensions matching [quad]'s coordinate space. */
    val displayWidth: Int = 0,
    val displayHeight: Int = 0,
    val source: LuminanceDetectionSource = LuminanceDetectionSource.COMPONENT,
    /** Normalized prominence of the selected centerfold gutter edge. */
    val gutterConfidence: Double? = null,
)

private data class VerticalFeatureEvidence(
    val offsetRatio: Double,
    val confidence: Double,
)

/**
 * Low-allocation luminance detector for live framing guidance.
 *
 * The CameraX Y plane is sampled into a small grid. Regions whose luminance
 * differs from the border are ranked inside the central guide area, so a large
 * rectangle elsewhere in view cannot displace the comic candidate. The chosen
 * region's top/bottom edge spans form an ordered quad. A dominant internal
 * horizontal edge is also reported for the rotated centerfold gutter guide. The server
 * remains authoritative for the captured still; this detector only drives the
 * advisory live Ready gate.
 */
class LuminanceQuadDetector(
    private val targetGridWidth: Int = 96,
    private val minimumForegroundFraction: Double = 0.08,
) {
    init {
        require(targetGridWidth >= 24) { "targetGridWidth must be at least 24" }
        require(minimumForegroundFraction in 0.01..0.75) {
            "minimumForegroundFraction must be between 0.01 and 0.75"
        }
    }

    fun detect(
        width: Int,
        height: Int,
        yPlane: ByteBuffer,
        rowStride: Int,
        pixelStride: Int,
        rotationDegrees: Int = 0,
        connectSeparatedRegions: Boolean = true,
        archetype: Archetype? = null,
        targetWidth: Int = 0,
        targetHeight: Int = 0,
    ): LuminanceDetection {
        if (width <= 0 || height <= 0 || rowStride <= 0 || pixelStride <= 0) {
            return LuminanceDetection(null)
        }
        val baseOffset = yPlane.position()
        val requiredLastIndex = (height - 1).toLong() * rowStride +
            (width - 1).toLong() * pixelStride
        if (requiredLastIndex !in 0 until yPlane.remaining().toLong()) {
            return LuminanceDetection(null)
        }

        val rotation = ((rotationDegrees % 360) + 360) % 360
        if (rotation !in setOf(0, 90, 180, 270)) return LuminanceDetection(null)
        val displayWidth = if (rotation == 90 || rotation == 270) height else width
        val displayHeight = if (rotation == 90 || rotation == 270) width else height

        val gridWidth = targetGridWidth.coerceAtMost(displayWidth)
        val gridHeight = ((displayHeight.toDouble() / displayWidth) * gridWidth)
            .roundToInt()
            .coerceIn(24.coerceAtMost(displayHeight), 96.coerceAtMost(displayHeight))
        if (gridWidth < 4 || gridHeight < 4) return LuminanceDetection(null)

        val grid = IntArray(gridWidth * gridHeight)
        val source = yPlane.duplicate()
        for (gy in 0 until gridHeight) {
            for (gx in 0 until gridWidth) {
                val dx = ((gx + 0.5) * displayWidth / gridWidth)
                    .toInt().coerceAtMost(displayWidth - 1)
                val dy = ((gy + 0.5) * displayHeight / gridHeight)
                    .toInt().coerceAtMost(displayHeight - 1)
                val (sx, sy) = when (rotation) {
                    0 -> dx to dy
                    90 -> dy to (height - 1 - dx)
                    180 -> (width - 1 - dx) to (height - 1 - dy)
                    else -> (width - 1 - dy) to dx
                }
                grid[gy * gridWidth + gx] =
                    source.get(baseOffset + sy * rowStride + sx * pixelStride).toInt() and 0xff
            }
        }

        fun frameX(gridX: Double): Double = (gridX + 0.5) * displayWidth / gridWidth
        fun frameY(gridY: Double): Double = (gridY + 0.5) * displayHeight / gridHeight

        // Real comic covers can be mostly black while their typography and
        // artwork are extremely bright. Global foreground segmentation then
        // finds the artwork instead of the cover. For flat/angled capture,
        // first look for four continuous luminance edges near the visible
        // guide. This remains fail-closed: all four supported edges and a
        // guide-sized convex quad are required.
        var guidedGridQuad: Quad? = null
        val guidedQuad = if (
            archetype != null &&
            targetWidth > 0 &&
            targetHeight > 0
        ) {
            val expectedSource = GuideOverlayGeometry.targetInSource(
                archetype,
                displayWidth,
                displayHeight,
                targetWidth,
                targetHeight,
            )
            val expectedGrid = Quad(
                expectedSource.corners.map { point ->
                    Pt(
                        x = point.x * gridWidth / displayWidth - 0.5,
                        y = point.y * gridHeight / displayHeight - 0.5,
                    )
                },
            )
            guideEdgeQuad(grid, gridWidth, gridHeight, expectedGrid)
                .also { guidedGridQuad = it }
                ?.let { gridQuad ->
                Quad(
                    gridQuad.corners.map { point ->
                        Pt(frameX(point.x), frameY(point.y))
                    },
                )
            }
        } else {
            null
        }
        if (guidedQuad != null &&
            guidedQuad.isConvex() &&
            guidedQuad.area() >= displayWidth * displayHeight * MIN_QUAD_AREA_FRACTION
        ) {
            val gutterFeature = if (archetype == Archetype.CENTERFOLD) {
                guidedGridQuad?.let { gridQuad ->
                    dominantHorizontalFeatureInside(
                        grid = grid,
                        gridWidth = gridWidth,
                        gridHeight = gridHeight,
                        quad = gridQuad,
                    )
                }
            } else {
                null
            }
            return LuminanceDetection(
                quad = guidedQuad,
                verticalFeatureOffsetRatio = gutterFeature?.offsetRatio,
                displayWidth = displayWidth,
                displayHeight = displayHeight,
                source = LuminanceDetectionSource.GUIDE_EDGES,
                gutterConfidence = gutterFeature?.confidence,
            )
        }

        val border = mutableListOf<Int>()
        for (y in 0 until gridHeight) {
            for (x in 0 until gridWidth) {
                if (x < 2 || x >= gridWidth - 2 || y < 2 || y >= gridHeight - 2) {
                    border += grid[y * gridWidth + x]
                }
            }
        }
        val background = median(border)
        val borderMad = median(border.map { abs(it - background) })
        val threshold = maxOf(MIN_LUMINANCE_CONTRAST, borderMad * 3 + 8)
        val foreground = BooleanArray(grid.size) { index ->
            abs(grid[index] - background) >= threshold
        }
        if (connectSeparatedRegions) {
            closeSmallGaps(foreground, gridWidth, gridHeight)
        }

        val component = bestGuideCenteredComponent(foreground, gridWidth, gridHeight)
        if (component.size < grid.size * minimumForegroundFraction) {
            return LuminanceDetection(null)
        }
        val componentMask = BooleanArray(grid.size)
        component.forEach { componentMask[it] = true }

        val points = component.map { index ->
            Pt((index % gridWidth).toDouble(), (index / gridWidth).toDouble())
        }
        if (points.map { it.y }.distinct().size < gridHeight * MIN_VERTICAL_COVERAGE) {
            return LuminanceDetection(null)
        }
        val topLeft = points.minBy { it.x + it.y }
        val topRight = points.maxBy { it.x - it.y }
        val bottomRight = points.maxBy { it.x + it.y }
        val bottomLeft = points.minBy { it.x - it.y }
        if (setOf(topLeft, topRight, bottomRight, bottomLeft).size != 4) {
            return LuminanceDetection(null)
        }

        val quad = Quad(
            listOf(
                Pt(frameX(topLeft.x), frameY(topLeft.y)),
                Pt(frameX(topRight.x), frameY(topRight.y)),
                Pt(frameX(bottomRight.x), frameY(bottomRight.y)),
                Pt(frameX(bottomLeft.x), frameY(bottomLeft.y)),
            ),
        )
        if (!quad.isConvex() || quad.area() < displayWidth * displayHeight * MIN_QUAD_AREA_FRACTION) {
            return LuminanceDetection(null)
        }

        val gutterFeature = if (archetype == Archetype.CENTERFOLD) {
            dominantHorizontalFeature(
                grid = grid,
                componentMask = componentMask,
                gridWidth = gridWidth,
                gridHeight = gridHeight,
                left = component.minOf { it % gridWidth },
                right = component.maxOf { it % gridWidth },
                top = component.minOf { it / gridWidth },
                bottom = component.maxOf { it / gridWidth },
            )
        } else {
            dominantVerticalFeature(
                grid = grid,
                componentMask = componentMask,
                gridWidth = gridWidth,
                gridHeight = gridHeight,
                left = component.minOf { it % gridWidth },
                right = component.maxOf { it % gridWidth },
                top = component.minOf { it / gridWidth },
                bottom = component.maxOf { it / gridWidth },
            )
        }
        return LuminanceDetection(
            quad = quad,
            verticalFeatureOffsetRatio = gutterFeature?.offsetRatio,
            displayWidth = displayWidth,
            displayHeight = displayHeight,
            gutterConfidence = gutterFeature?.confidence,
        )
    }

    private data class VerticalGuideLine(val slope: Double, val bias: Double) {
        fun xAt(y: Double): Double = slope * y + bias
    }

    private data class HorizontalGuideLine(val slope: Double, val bias: Double) {
        fun yAt(x: Double): Double = slope * x + bias
    }

    /** Guided four-edge search in sampled-grid coordinates. */
    private fun guideEdgeQuad(
        grid: IntArray,
        width: Int,
        height: Int,
        expected: Quad,
    ): Quad? {
        val expectedWidth = expected.meanWidth()
        val expectedHeight = expected.height()
        if (expectedWidth < 8.0 || expectedHeight < 12.0) return null

        val verticalStart = (
            minOf(expected.topLeft.y, expected.topRight.y) + expectedHeight * GUIDE_EDGE_END_INSET
            ).roundToInt().coerceIn(1, height - 2)
        val verticalEnd = (
            maxOf(expected.bottomLeft.y, expected.bottomRight.y) - expectedHeight * GUIDE_EDGE_END_INSET
            ).roundToInt().coerceIn(1, height - 2)
        val horizontalStart = (
            minOf(expected.topLeft.x, expected.bottomLeft.x) + expectedWidth * GUIDE_EDGE_END_INSET
            ).roundToInt().coerceIn(1, width - 2)
        val horizontalEnd = (
            maxOf(expected.topRight.x, expected.bottomRight.x) - expectedWidth * GUIDE_EDGE_END_INSET
            ).roundToInt().coerceIn(1, width - 2)
        if (verticalStart >= verticalEnd || horizontalStart >= horizontalEnd) return null

        val left = searchVerticalGuideLine(
            grid,
            width,
            height,
            expected.topLeft,
            expected.bottomLeft,
            verticalStart,
            verticalEnd,
            (expectedWidth * GUIDE_VERTICAL_SEARCH_RATIO).roundToInt(),
        ) ?: return null
        val right = searchVerticalGuideLine(
            grid,
            width,
            height,
            expected.topRight,
            expected.bottomRight,
            verticalStart,
            verticalEnd,
            (expectedWidth * GUIDE_VERTICAL_SEARCH_RATIO).roundToInt(),
        ) ?: return null
        val top = searchHorizontalGuideLine(
            grid,
            width,
            height,
            expected.topLeft,
            expected.topRight,
            horizontalStart,
            horizontalEnd,
            (expectedHeight * GUIDE_HORIZONTAL_SEARCH_RATIO).roundToInt(),
        ) ?: return null
        val bottom = searchHorizontalGuideLine(
            grid,
            width,
            height,
            expected.bottomLeft,
            expected.bottomRight,
            horizontalStart,
            horizontalEnd,
            (expectedHeight * GUIDE_HORIZONTAL_SEARCH_RATIO).roundToInt(),
        ) ?: return null

        val quad = Quad(
            listOf(
                intersect(left, top) ?: return null,
                intersect(right, top) ?: return null,
                intersect(right, bottom) ?: return null,
                intersect(left, bottom) ?: return null,
            ),
        )
        if (!quad.isConvex()) return null
        val widthRatio = quad.meanWidth() / expectedWidth
        val heightRatio = quad.height() / expectedHeight
        return quad.takeIf {
            widthRatio in GUIDE_MIN_SIZE_RATIO..GUIDE_MAX_SIZE_RATIO &&
                heightRatio in GUIDE_MIN_SIZE_RATIO..GUIDE_MAX_SIZE_RATIO
        }
    }

    private fun searchVerticalGuideLine(
        grid: IntArray,
        width: Int,
        height: Int,
        first: Pt,
        second: Pt,
        start: Int,
        end: Int,
        searchRadius: Int,
    ): VerticalGuideLine? {
        if (kotlin.math.abs(second.y - first.y) < 1.0) return null
        val expectedSlope = (second.x - first.x) / (second.y - first.y)
        val expectedBias = first.x - expectedSlope * first.y
        val center = (start + end) / 2.0
        var best: VerticalGuideLine? = null
        var bestScore = Double.NEGATIVE_INFINITY
        for (offset in -searchRadius.coerceAtLeast(2)..searchRadius.coerceAtLeast(2)) {
            GUIDE_SLOPE_DELTAS.forEach { delta ->
                val line = VerticalGuideLine(
                    slope = expectedSlope + delta,
                    bias = expectedBias + offset - delta * center,
                )
                var support = 0
                var strengthTotal = 0.0
                var samples = 0
                for (y in start..end) {
                    val x = line.xAt(y.toDouble()).roundToInt()
                    if (x !in 1 until width - 1 || y !in 1 until height - 1) continue
                    val strength = abs(grid[y * width + x + 1] - grid[y * width + x - 1])
                    if (strength >= MIN_GUIDE_EDGE_STRENGTH) support++
                    strengthTotal += minOf(strength, GUIDE_EDGE_STRENGTH_CAP)
                    samples++
                }
                if (samples == 0) return@forEach
                val supportRatio = support.toDouble() / samples
                val meanStrength = strengthTotal / samples
                if (supportRatio < MIN_GUIDE_EDGE_SUPPORT || meanStrength < MIN_GUIDE_EDGE_MEAN) {
                    return@forEach
                }
                val score = meanStrength + supportRatio * GUIDE_SUPPORT_WEIGHT -
                    kotlin.math.abs(offset) * GUIDE_OFFSET_PENALTY -
                    kotlin.math.abs(delta) * GUIDE_SLOPE_PENALTY
                if (score > bestScore) {
                    bestScore = score
                    best = line
                }
            }
        }
        return best
    }

    private fun searchHorizontalGuideLine(
        grid: IntArray,
        width: Int,
        height: Int,
        first: Pt,
        second: Pt,
        start: Int,
        end: Int,
        searchRadius: Int,
    ): HorizontalGuideLine? {
        if (kotlin.math.abs(second.x - first.x) < 1.0) return null
        val expectedSlope = (second.y - first.y) / (second.x - first.x)
        val expectedBias = first.y - expectedSlope * first.x
        val center = (start + end) / 2.0
        var best: HorizontalGuideLine? = null
        var bestScore = Double.NEGATIVE_INFINITY
        for (offset in -searchRadius.coerceAtLeast(2)..searchRadius.coerceAtLeast(2)) {
            GUIDE_SLOPE_DELTAS.forEach { delta ->
                val line = HorizontalGuideLine(
                    slope = expectedSlope + delta,
                    bias = expectedBias + offset - delta * center,
                )
                var support = 0
                var strengthTotal = 0.0
                var samples = 0
                for (x in start..end) {
                    val y = line.yAt(x.toDouble()).roundToInt()
                    if (x !in 1 until width - 1 || y !in 1 until height - 1) continue
                    val strength = abs(grid[(y + 1) * width + x] - grid[(y - 1) * width + x])
                    if (strength >= MIN_GUIDE_EDGE_STRENGTH) support++
                    strengthTotal += minOf(strength, GUIDE_EDGE_STRENGTH_CAP)
                    samples++
                }
                if (samples == 0) return@forEach
                val supportRatio = support.toDouble() / samples
                val meanStrength = strengthTotal / samples
                if (supportRatio < MIN_GUIDE_EDGE_SUPPORT || meanStrength < MIN_GUIDE_EDGE_MEAN) {
                    return@forEach
                }
                val score = meanStrength + supportRatio * GUIDE_SUPPORT_WEIGHT -
                    kotlin.math.abs(offset) * GUIDE_OFFSET_PENALTY -
                    kotlin.math.abs(delta) * GUIDE_SLOPE_PENALTY
                if (score > bestScore) {
                    bestScore = score
                    best = line
                }
            }
        }
        return best
    }

    private fun intersect(vertical: VerticalGuideLine, horizontal: HorizontalGuideLine): Pt? {
        val denominator = 1.0 - horizontal.slope * vertical.slope
        if (kotlin.math.abs(denominator) < 0.05) return null
        val y = (horizontal.slope * vertical.bias + horizontal.bias) / denominator
        return Pt(vertical.xAt(y), y)
    }

    private fun bestGuideCenteredComponent(
        foreground: BooleanArray,
        width: Int,
        height: Int,
    ): List<Int> {
        val visited = BooleanArray(foreground.size)
        var best = emptyList<Int>()
        var bestCenterDistance = Double.POSITIVE_INFINITY
        val minimumComponentSize = foreground.size * minimumForegroundFraction
        val queue = IntArray(foreground.size)

        for (start in foreground.indices) {
            if (!foreground[start] || visited[start]) continue
            var head = 0
            var tail = 0
            queue[tail++] = start
            visited[start] = true
            val component = mutableListOf<Int>()
            while (head < tail) {
                val current = queue[head++]
                component += current
                val x = current % width
                val y = current / width
                fun enqueue(next: Int) {
                    if (next in foreground.indices && foreground[next] && !visited[next]) {
                        visited[next] = true
                        queue[tail++] = next
                    }
                }
                if (x > 0) enqueue(current - 1)
                if (x + 1 < width) enqueue(current + 1)
                if (y > 0) enqueue(current - width)
                if (y + 1 < height) enqueue(current + width)
            }
            val centerX = component.sumOf { it % width }.toDouble() / component.size / width
            val centerY = component.sumOf { it / width }.toDouble() / component.size / height
            val centerFallsInGuide = centerX in MIN_COMPONENT_CENTER_X..MAX_COMPONENT_CENTER_X &&
                centerY in MIN_COMPONENT_CENTER_Y..MAX_COMPONENT_CENTER_Y
            if (!centerFallsInGuide || component.size < minimumComponentSize) continue
            val centerDistance =
                (centerX - GUIDE_CENTER_X) * (centerX - GUIDE_CENTER_X) +
                    (centerY - GUIDE_CENTER_Y) * (centerY - GUIDE_CENTER_Y)
            val clearlyCloser = centerDistance < bestCenterDistance - CENTER_DISTANCE_TIE
            val effectivelyTied = abs(centerDistance - bestCenterDistance) <= CENTER_DISTANCE_TIE
            if (clearlyCloser || (effectivelyTied && component.size > best.size)) {
                best = component
                bestCenterDistance = centerDistance
            }
        }
        return best
    }

    /** Joins page/cover regions separated by a narrow dark gutter or highlight. */
    private fun closeSmallGaps(mask: BooleanArray, width: Int, height: Int) {
        repeat(2) {
            val additions = mutableListOf<Int>()
            for (y in 1 until height - 1) {
                for (x in 1 until width - 1) {
                    val index = y * width + x
                    if (mask[index]) continue
                    val horizontalBridge =
                        (1..MAX_CLOSING_GAP).any { distance ->
                            x - distance >= 0 && mask[index - distance]
                        } &&
                            (1..MAX_CLOSING_GAP).any { distance ->
                                x + distance < width && mask[index + distance]
                            }
                    val verticalBridge =
                        (1..MAX_CLOSING_GAP).any { distance ->
                            y - distance >= 0 && mask[index - distance * width]
                        } &&
                            (1..MAX_CLOSING_GAP).any { distance ->
                                y + distance < height && mask[index + distance * width]
                            }
                    if (horizontalBridge || verticalBridge) additions += index
                }
            }
            additions.forEach { mask[it] = true }
        }
    }

    private fun dominantVerticalFeature(
        grid: IntArray,
        componentMask: BooleanArray,
        gridWidth: Int,
        gridHeight: Int,
        left: Int,
        right: Int,
        top: Int,
        bottom: Int,
        maximumOffsetRatio: Double = 1.0,
    ): VerticalFeatureEvidence? {
        val span = right - left
        if (span < 8) return null
        val inset = maxOf(2, (span * 0.15).roundToInt())
        val center = (left + right) / 2.0
        val halfWidth = span / 2.0
        val firstX = maxOf(
            left + inset,
            (center - halfWidth * maximumOffsetRatio.coerceIn(0.1, 1.0)).roundToInt(),
        )
        val lastX = minOf(
            right - inset,
            (center + halfWidth * maximumOffsetRatio.coerceIn(0.1, 1.0)).roundToInt(),
        )
        if (firstX >= lastX) return null

        val scored = (firstX..lastX).mapNotNull { x ->
            var total = 0.0
            var count = 0
            for (y in maxOf(1, top)..minOf(gridHeight - 2, bottom)) {
                val center = y * gridWidth + x
                if (!componentMask[center] ||
                    !componentMask[center - 1] ||
                    !componentMask[center + 1]
                ) {
                    continue
                }
                total += abs(grid[center + 1] - grid[center - 1])
                count++
            }
            if (count == 0) null else x to total / count
        }
        if (scored.isEmpty()) return null
        val typicalScore = median(scored.map { it.second.roundToInt() })
        val best = scored.maxBy { it.second }
        if (best.second < MIN_VERTICAL_FEATURE_SCORE ||
            best.second < typicalScore + MIN_VERTICAL_FEATURE_PROMINENCE
        ) {
            return null
        }
        val prominence = best.second - typicalScore
        val confidence = minOf(
            best.second / (MIN_VERTICAL_FEATURE_SCORE * 2.0),
            prominence / (MIN_VERTICAL_FEATURE_PROMINENCE * 2.0),
        ).coerceIn(0.0, 1.0)
        return VerticalFeatureEvidence(
            offsetRatio = ((best.first - center) / halfWidth).coerceIn(-1.0, 1.0),
            confidence = confidence,
        )
    }

    /** Gutter search for a guide-edge centerfold quad spanning two differently colored pages. */
    private fun dominantVerticalFeatureInside(
        grid: IntArray,
        gridWidth: Int,
        gridHeight: Int,
        quad: Quad,
    ): VerticalFeatureEvidence? {
        val left = quad.corners.minOf { it.x }.roundToInt().coerceIn(0, gridWidth - 1)
        val right = quad.corners.maxOf { it.x }.roundToInt().coerceIn(0, gridWidth - 1)
        val top = quad.corners.minOf { it.y }.roundToInt().coerceIn(0, gridHeight - 1)
        val bottom = quad.corners.maxOf { it.y }.roundToInt().coerceIn(0, gridHeight - 1)
        if (left >= right || top >= bottom) return null
        val interior = BooleanArray(grid.size)
        for (y in top..bottom) {
            for (x in left..right) {
                interior[y * gridWidth + x] = true
            }
        }
        return dominantVerticalFeature(
            grid = grid,
            componentMask = interior,
            gridWidth = gridWidth,
            gridHeight = gridHeight,
            left = left,
            right = right,
            top = top,
            bottom = bottom,
            maximumOffsetRatio = CENTERFOLD_GUTTER_SEARCH_RATIO,
        )
    }

    private fun dominantHorizontalFeature(
        grid: IntArray,
        componentMask: BooleanArray,
        gridWidth: Int,
        gridHeight: Int,
        left: Int,
        right: Int,
        top: Int,
        bottom: Int,
        maximumOffsetRatio: Double = 1.0,
    ): VerticalFeatureEvidence? {
        val span = bottom - top
        if (span < 8) return null
        val inset = maxOf(2, (span * 0.15).roundToInt())
        val center = (top + bottom) / 2.0
        val halfHeight = span / 2.0
        val firstY = maxOf(
            top + inset,
            (center - halfHeight * maximumOffsetRatio.coerceIn(0.1, 1.0)).roundToInt(),
        )
        val lastY = minOf(
            bottom - inset,
            (center + halfHeight * maximumOffsetRatio.coerceIn(0.1, 1.0)).roundToInt(),
        )
        if (firstY >= lastY) return null

        val scored = (firstY..lastY).mapNotNull { y ->
            var total = 0.0
            var count = 0
            for (x in maxOf(1, left)..minOf(gridWidth - 2, right)) {
                val centerIndex = y * gridWidth + x
                if (!componentMask[centerIndex] ||
                    !componentMask[centerIndex - gridWidth] ||
                    !componentMask[centerIndex + gridWidth]
                ) {
                    continue
                }
                total += abs(grid[centerIndex + gridWidth] - grid[centerIndex - gridWidth])
                count++
            }
            if (count == 0) null else y to total / count
        }
        if (scored.isEmpty()) return null
        val typicalScore = median(scored.map { it.second.roundToInt() })
        val best = scored.maxBy { it.second }
        if (best.second < MIN_VERTICAL_FEATURE_SCORE ||
            best.second < typicalScore + MIN_VERTICAL_FEATURE_PROMINENCE
        ) {
            return null
        }
        val prominence = best.second - typicalScore
        val confidence = minOf(
            best.second / (MIN_VERTICAL_FEATURE_SCORE * 2.0),
            prominence / (MIN_VERTICAL_FEATURE_PROMINENCE * 2.0),
        ).coerceIn(0.0, 1.0)
        return VerticalFeatureEvidence(
            offsetRatio = ((best.first - center) / halfHeight).coerceIn(-1.0, 1.0),
            confidence = confidence,
        )
    }

    /** Gutter search for a rotated centerfold quad spanning two stacked pages. */
    private fun dominantHorizontalFeatureInside(
        grid: IntArray,
        gridWidth: Int,
        gridHeight: Int,
        quad: Quad,
    ): VerticalFeatureEvidence? {
        val left = quad.corners.minOf { it.x }.roundToInt().coerceIn(0, gridWidth - 1)
        val right = quad.corners.maxOf { it.x }.roundToInt().coerceIn(0, gridWidth - 1)
        val top = quad.corners.minOf { it.y }.roundToInt().coerceIn(0, gridHeight - 1)
        val bottom = quad.corners.maxOf { it.y }.roundToInt().coerceIn(0, gridHeight - 1)
        if (left >= right || top >= bottom) return null
        val interior = BooleanArray(grid.size)
        for (y in top..bottom) {
            for (x in left..right) {
                interior[y * gridWidth + x] = true
            }
        }
        return dominantHorizontalFeature(
            grid = grid,
            componentMask = interior,
            gridWidth = gridWidth,
            gridHeight = gridHeight,
            left = left,
            right = right,
            top = top,
            bottom = bottom,
            maximumOffsetRatio = CENTERFOLD_GUTTER_SEARCH_RATIO,
        )
    }

    private fun median(values: List<Int>): Int {
        if (values.isEmpty()) return 0
        val sorted = values.sorted()
        return sorted[sorted.size / 2]
    }

    private companion object {
        const val MIN_LUMINANCE_CONTRAST = 18
        const val MIN_VERTICAL_COVERAGE = 0.20
        const val MIN_QUAD_AREA_FRACTION = 0.05
        const val MIN_VERTICAL_FEATURE_SCORE = 18.0
        const val MIN_VERTICAL_FEATURE_PROMINENCE = 8
        const val MAX_CLOSING_GAP = 2
        const val MIN_COMPONENT_CENTER_X = 0.16
        const val MAX_COMPONENT_CENTER_X = 0.84
        const val MIN_COMPONENT_CENTER_Y = 0.04
        const val MAX_COMPONENT_CENTER_Y = 0.80
        const val GUIDE_CENTER_X = 0.50
        const val GUIDE_CENTER_Y = 0.38
        const val CENTER_DISTANCE_TIE = 0.0025
        const val GUIDE_EDGE_END_INSET = 0.10
        const val GUIDE_VERTICAL_SEARCH_RATIO = 0.20
        const val GUIDE_HORIZONTAL_SEARCH_RATIO = 0.14
        const val MIN_GUIDE_EDGE_STRENGTH = 16
        const val MIN_GUIDE_EDGE_SUPPORT = 0.40
        const val MIN_GUIDE_EDGE_MEAN = 10.0
        const val GUIDE_EDGE_STRENGTH_CAP = 60
        const val GUIDE_SUPPORT_WEIGHT = 20.0
        // Boundary continuity matters, but proximity to the user-visible guide
        // must win over a much brighter title/spine line inside the cover.
        const val GUIDE_OFFSET_PENALTY = 7.0
        const val GUIDE_SLOPE_PENALTY = 12.0
        const val GUIDE_MIN_SIZE_RATIO = 0.55
        const val GUIDE_MAX_SIZE_RATIO = 1.25
        const val CENTERFOLD_GUTTER_SEARCH_RATIO = 0.40
        val GUIDE_SLOPE_DELTAS = doubleArrayOf(-0.12, -0.08, -0.04, 0.0, 0.04, 0.08, 0.12)
    }
}
