package com.comicgrader.app.detection

import java.nio.ByteBuffer
import kotlin.math.abs
import kotlin.test.Test
import kotlin.test.assertIs
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class LuminanceQuadDetectorTest {
    private val detector = LuminanceQuadDetector(targetGridWidth = 48)

    @Test
    fun detectsBookQuadAndCenteredGutterFromLumaPlane() {
        val frame = lumaFrame(160, 120, background = 28)
        fillRect(frame, 160, left = 24, top = 10, right = 136, bottom = 110, value = 178)
        // The gutter can be as dark as the background; morphological closing
        // must keep both pages in one book component while preserving the edge.
        fillRect(frame, 160, left = 78, top = 10, right = 82, bottom = 110, value = 28)

        val detection = detect(frame, 160, 120)
        val quad = assertNotNull(detection.quad)
        assertTrue(detection.displayWidth == 160)
        assertTrue(detection.displayHeight == 120)
        assertTrue(quad.area() > 8_000.0)
        assertTrue(abs(quad.rollDeg()) < 2.0)
        assertTrue(abs(assertNotNull(detection.verticalFeatureOffsetRatio)) < 0.10)
    }

    @Test
    fun featurelessFrameFailsClosed() {
        val frame = lumaFrame(160, 120, background = 100)
        assertNull(detect(frame, 160, 120).quad)
    }

    @Test
    fun detectsTrapezoidForAngledGuidance() {
        val width = 160
        val height = 120
        val frame = lumaFrame(width, height, background = 25)
        for (y in 18..102) {
            val progress = (y - 18) / 84.0
            val left = (20 + 16 * progress).toInt()
            val right = (140 - 16 * progress).toInt()
            for (x in left..right) frame[y * width + x] = 180.toByte()
        }

        val quad = assertNotNull(detect(frame, width, height).quad)
        assertIs<QuadClassification.Angled>(QuadClassifier.classify(quad, calibratedFullWidthPx = 130.0))
    }

    @Test
    fun honorsImageProxyClockwiseRotation() {
        // Raw sensor frame is portrait. After a 90-degree clockwise rotation,
        // the horizontal internal line becomes the displayed vertical gutter.
        val width = 120
        val height = 160
        val frame = lumaFrame(width, height, background = 30)
        fillRect(frame, width, left = 10, top = 24, right = 110, bottom = 136, value = 180)
        fillRect(frame, width, left = 10, top = 78, right = 110, bottom = 82, value = 55)

        val detection = detector.detect(
            width,
            height,
            ByteBuffer.wrap(frame),
            rowStride = width,
            pixelStride = 1,
            rotationDegrees = 90,
        )
        assertNotNull(detection.quad)
        assertTrue(detection.displayWidth == 160)
        assertTrue(detection.displayHeight == 120)
        assertTrue(abs(assertNotNull(detection.verticalFeatureOffsetRatio)) < 0.12)
    }

    @Test
    fun honorsNonZeroPlaneBufferPosition() {
        val width = 80
        val height = 60
        val frame = lumaFrame(width, height, background = 20)
        fillRect(frame, width, left = 12, top = 6, right = 68, bottom = 54, value = 180)
        val buffer = ByteBuffer.allocate(frame.size + 9)
        buffer.position(9)
        buffer.put(frame)
        buffer.limit(buffer.position())
        buffer.position(9)

        val detection = detector.detect(width, height, buffer, width, 1)
        assertNotNull(detection.quad)
    }

    @Test
    fun honorsPaddedImageProxyRowStride() {
        val width = 80
        val height = 60
        val rowStride = 88
        val tight = lumaFrame(width, height, background = 24)
        fillRect(tight, width, left = 12, top = 6, right = 68, bottom = 54, value = 176)
        val padded = ByteArray(rowStride * height)
        for (y in 0 until height) {
            tight.copyInto(
                padded,
                destinationOffset = y * rowStride,
                startIndex = y * width,
                endIndex = (y + 1) * width,
            )
        }

        val detection = detector.detect(
            width,
            height,
            ByteBuffer.wrap(padded),
            rowStride = rowStride,
            pixelStride = 1,
        )
        assertNotNull(detection.quad)
    }

    @Test
    fun centralPaperWinsOverLargerRectangleInTheCorner() {
        val width = 200
        val height = 160
        val frame = lumaFrame(width, height, background = 25)
        // Central paper/comic candidate.
        fillRect(frame, width, left = 40, top = 30, right = 95, bottom = 130, value = 180)
        // A larger laptop-like rectangle near the right edge. Proximity to
        // the guide center, not raw component size, must select the paper.
        fillRect(frame, width, left = 145, top = 10, right = 195, bottom = 150, value = 180)

        val quad = assertNotNull(detect(frame, width, height).quad)
        val centerX = quad.corners.sumOf { it.x } / quad.corners.size

        assertTrue(centerX < width * 0.60, "the central paper must win over the corner rectangle")
    }

    @Test
    fun flatCaptureDoesNotJoinPaperToNearbyCornerRectangle() {
        val width = 200
        val height = 160
        val frame = lumaFrame(width, height, background = 25)
        fillRect(frame, width, left = 30, top = 25, right = 140, bottom = 135, value = 180)
        fillRect(frame, width, left = 150, top = 10, right = 195, bottom = 150, value = 180)

        val detection = detector.detect(
            width,
            height,
            ByteBuffer.wrap(frame),
            rowStride = width,
            pixelStride = 1,
            connectSeparatedRegions = false,
        )
        val quad = assertNotNull(detection.quad)

        assertTrue(quad.corners.maxOf { it.x } < 150.0)
    }

    @Test
    fun guideEdgeSearchFindsDarkPatternedCoverInsteadOfInteriorArtwork() {
        val width = 200
        val height = 300
        val frame = lumaFrame(width, height, background = 70)
        // A dark outer border makes the legacy global-background estimate
        // match the cover rather than the surrounding table.
        fillRect(frame, width, left = 0, top = 0, right = width, bottom = 8, value = 30)
        fillRect(frame, width, left = 0, top = height - 8, right = width, bottom = height, value = 30)
        fillRect(frame, width, left = 0, top = 0, right = 8, bottom = height, value = 30)
        fillRect(frame, width, left = width - 8, top = 0, right = width, bottom = height, value = 30)

        // Dark comic aligned to the FIT_CENTER flat guide.
        fillRect(frame, width, left = 24, top = 27, right = 176, bottom = 263, value = 30)
        // Bright title/spine/artwork fragments that must not become the quad.
        fillRect(frame, width, left = 44, top = 40, right = 156, bottom = 76, value = 195)
        fillRect(frame, width, left = 32, top = 40, right = 43, bottom = 230, value = 210)
        fillRect(frame, width, left = 68, top = 92, right = 132, bottom = 152, value = 175)
        fillRect(frame, width, left = 122, top = 166, right = 164, bottom = 224, value = 205)

        val detection = detector.detect(
            width,
            height,
            ByteBuffer.wrap(frame),
            rowStride = width,
            pixelStride = 1,
            connectSeparatedRegions = false,
            archetype = Archetype.FLAT,
            targetWidth = width,
            targetHeight = height,
        )
        val quad = assertNotNull(detection.quad)

        assertEquals(LuminanceDetectionSource.GUIDE_EDGES, detection.source)
        assertTrue(abs(quad.topLeft.x - 24.0) < 15.0, "quad=$quad")
        assertTrue(abs(quad.topRight.x - 176.0) < 15.0, "quad=$quad")
        assertTrue(abs(quad.topLeft.y - 27.0) < 12.0, "quad=$quad")
        assertTrue(abs(quad.bottomLeft.y - 263.0) < 12.0, "quad=$quad")
        assertTrue(quad.meanWidth() / quad.height() in 0.55..0.75, "quad=$quad")
    }

    @Test
    fun guideEdgeSearchStillRejectsFeaturelessFrame() {
        val width = 200
        val height = 300
        val detection = detector.detect(
            width,
            height,
            ByteBuffer.wrap(lumaFrame(width, height, background = 80)),
            rowStride = width,
            pixelStride = 1,
            connectSeparatedRegions = false,
            archetype = Archetype.FLAT,
            targetWidth = width,
            targetHeight = height,
        )

        assertNull(detection.quad)
    }

    @Test
    fun centerfoldGuideEdgesSpanBothPagesAndFindTheCentralGutter() {
        val width = 200
        val height = 300
        val frame = lumaFrame(width, height, background = 25)
        // With the UI locked portrait, the rotated spread guide is tall. The
        // two pages are stacked in preview coordinates and the gutter runs
        // horizontally through the middle.
        fillRect(frame, width, left = 4, top = 25, right = 196, bottom = 150, value = 175)
        fillRect(frame, width, left = 4, top = 150, right = 196, bottom = 275, value = 125)
        fillRect(frame, width, left = 4, top = 148, right = 196, bottom = 152, value = 45)

        val detection = detector.detect(
            width,
            height,
            ByteBuffer.wrap(frame),
            rowStride = width,
            pixelStride = 1,
            connectSeparatedRegions = true,
            archetype = Archetype.CENTERFOLD,
            targetWidth = width,
            targetHeight = height,
        )
        val quad = assertNotNull(detection.quad)

        assertEquals(LuminanceDetectionSource.GUIDE_EDGES, detection.source)
        assertTrue(quad.meanWidth() > 180.0, "quad=$quad")
        assertTrue(quad.height() > 230.0, "quad=$quad")
        assertTrue(abs(assertNotNull(detection.verticalFeatureOffsetRatio)) < 0.10)
        assertTrue(assertNotNull(detection.gutterConfidence) > 0.0)
    }

    private fun detect(bytes: ByteArray, width: Int, height: Int): LuminanceDetection =
        detector.detect(
            width,
            height,
            ByteBuffer.wrap(bytes),
            rowStride = width,
            pixelStride = 1,
        )

    private fun lumaFrame(width: Int, height: Int, background: Int): ByteArray =
        ByteArray(width * height) { background.toByte() }

    private fun fillRect(
        frame: ByteArray,
        width: Int,
        left: Int,
        top: Int,
        right: Int,
        bottom: Int,
        value: Int,
    ) {
        for (y in top until bottom) {
            for (x in left until right) frame[y * width + x] = value.toByte()
        }
    }
}
