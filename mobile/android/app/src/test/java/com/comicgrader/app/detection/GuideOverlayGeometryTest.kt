package com.comicgrader.app.detection

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class GuideOverlayGeometryTest {

    @Test
    fun fitCenterMappingShowsTheCompletePortraitFrame() {
        val frame = LiveGuideFrame(
            sourceWidth = 400,
            sourceHeight = 300,
            quad = Quad(
                listOf(Pt(0.0, 0.0), Pt(400.0, 0.0), Pt(400.0, 300.0), Pt(0.0, 300.0)),
            ),
        )

        val mapped = GuideOverlayGeometry.mapFitCenter(frame, 300.0, 600.0)

        assertEquals(0.0, mapped.topLeft.x, 0.001)
        assertEquals(187.5, mapped.topLeft.y, 0.001)
        assertEquals(300.0, mapped.bottomRight.x, 0.001)
        assertEquals(412.5, mapped.bottomRight.y, 0.001)
    }

    @Test
    fun visibleTargetRoundTripsThroughSourceCoordinates() {
        val sourceTarget = GuideOverlayGeometry.targetInSource(
            archetype = Archetype.FLAT,
            sourceWidth = 480,
            sourceHeight = 640,
            targetWidth = 1080,
            targetHeight = 2364,
        )

        val mapped = GuideOverlayGeometry.mapFitCenter(
            LiveGuideFrame(480, 640, sourceTarget),
            targetWidth = 1080.0,
            targetHeight = 2364.0,
        )
        val visible = GuideOverlayGeometry.targetQuad(Archetype.FLAT, 1080.0, 2364.0)

        mapped.corners.zip(visible.corners).forEach { (actual, expected) ->
            assertEquals(expected.x, actual.x, 0.001)
            assertEquals(expected.y, actual.y, 0.001)
        }
    }

    @Test
    fun horizontalFeatureOffsetInterpolatesAcrossTrapezoid() {
        val quad = Quad(
            listOf(Pt(20.0, 10.0), Pt(80.0, 10.0), Pt(90.0, 90.0), Pt(10.0, 90.0)),
        )

        val centered = GuideOverlayGeometry.horizontalFeatureLine(quad, 0.0)!!
        assertEquals(50.0, centered.start.y, 0.001)
        assertEquals(50.0, centered.end.y, 0.001)

        val lower = GuideOverlayGeometry.horizontalFeatureLine(quad, 0.5)!!
        assertEquals(70.0, lower.start.y, 0.001)
        assertEquals(70.0, lower.end.y, 0.001)
    }

    @Test
    fun targetShapesRemainConvexAcrossSupportedArchetypes() {
        Archetype.entries.forEach { archetype ->
            val target = GuideOverlayGeometry.targetQuad(archetype, 1080.0, 2400.0)
            assertTrue(target.isConvex(), "$archetype target must stay convex")
            assertTrue(target.area() > 100_000.0)
        }
        val angled = GuideOverlayGeometry.targetQuad(Archetype.ANGLED, 1080.0, 2400.0)
        assertTrue(angled.sideTaper() > QuadClassifier.ANGLED_MIN_TAPER)
        val flat = GuideOverlayGeometry.targetQuad(Archetype.FLAT, 1080.0, 2400.0)
        assertEquals(2.0 / 3.0, angled.rightHeight() / angled.leftHeight(), 0.01)
        assertTrue(angled.leftHeight() > angled.topWidth())
        assertEquals(0.64, (angled.topRight.x - angled.topLeft.x) / 1080.0, 0.01)
        assertEquals(0.94, angled.leftHeight() / 1440.0, 0.01)
        assertEquals(0.542, angled.corners.sumOf { it.x } / 4.0 / 1080.0, 0.01)
        assertTrue(angled.topRight.y > angled.topLeft.y)
        assertTrue(angled.bottomRight.y < angled.bottomLeft.y)
        assertEquals(0.65, flat.meanWidth() / flat.height(), 0.001)
        val centerfold = GuideOverlayGeometry.targetQuad(Archetype.CENTERFOLD, 1080.0, 2400.0)
        assertEquals(1.0 / 1.30, centerfold.meanWidth() / centerfold.height(), 0.001)
    }

    @Test
    fun targetShapesStayInsideTheDedicatedCameraViewport() {
        val height = 1766.0

        val flat = GuideOverlayGeometry.targetQuad(Archetype.FLAT, 1080.0, height)
        assertTrue(flat.topLeft.y >= 0.0)
        assertTrue(flat.bottomLeft.y <= height)

        val angled = GuideOverlayGeometry.targetQuad(Archetype.ANGLED, 1080.0, height)
        assertTrue(angled.topLeft.y >= 0.0)
        assertTrue(angled.bottomLeft.y <= height)

        val centerfold = GuideOverlayGeometry.targetQuad(Archetype.CENTERFOLD, 1080.0, height)
        assertTrue(centerfold.topLeft.y >= 0.0)
        assertTrue(centerfold.bottomLeft.y <= height)
    }

    @Test
    fun landscapeAngledTargetRotatesWithThePreview() {
        val width = 2364.0
        val height = 470.0

        val angled = GuideOverlayGeometry.targetQuad(Archetype.ANGLED, width, height)
        // FIT_CENTER exposes a centered 4:3 camera image 626.67 px wide.
        val previewWidth = height * 4.0 / 3.0

        assertEquals(2.0 / 3.0, angled.topWidth() / angled.bottomWidth(), 0.01)
        assertEquals(0.94, angled.bottomWidth() / previewWidth, 0.01)
        assertEquals(0.64, (angled.bottomLeft.y - angled.topLeft.y) / height, 0.01)
        assertTrue(angled.bottomWidth() > angled.height())
        assertTrue(angled.topLeft.x > 0.0)
        assertTrue(angled.bottomRight.x < width)
    }

    @Test
    fun centerfoldTargetRotatesTallAndUsesNearlyTheFullPreview() {
        val centerfold = GuideOverlayGeometry.targetQuad(Archetype.CENTERFOLD, 1080.0, 1564.0)

        assertEquals(0.96, centerfold.meanWidth() / 1080.0, 0.01)
        assertEquals(1.0 / 1.30, centerfold.meanWidth() / centerfold.height(), 0.001)
        assertTrue(centerfold.height() > centerfold.meanWidth())
        assertTrue(centerfold.topLeft.x > 0.0)
        assertTrue(centerfold.topRight.x < 1080.0)
    }

    @Test
    fun rotatedCenterfoldTargetRemainsInsideAnUnexpectedLandscapeViewport() {
        val width = 2364.0
        val height = 1200.0
        val centerfold = GuideOverlayGeometry.targetQuad(Archetype.CENTERFOLD, width, height)

        assertEquals(1.0 / 1.30, centerfold.meanWidth() / centerfold.height(), 0.001)
        assertEquals(0.94, centerfold.height() / height, 0.01)
        assertTrue(centerfold.topLeft.x > 0.0)
        assertTrue(centerfold.topLeft.y > 0.0)
        assertTrue(centerfold.bottomRight.x < width)
        assertTrue(centerfold.bottomRight.y < height)
        assertEquals(width / 2.0, centerfold.corners.sumOf { it.x } / 4.0, 0.001)
        assertEquals(height / 2.0, centerfold.corners.sumOf { it.y } / 4.0, 0.001)
    }

    @Test
    fun foldedFlatTargetUsesMostOfTheCompleteSavedFrameWithMargin() {
        val flat = GuideOverlayGeometry.targetQuad(Archetype.FLAT, 1080.0, 1766.0)

        // FIT_CENTER shows the complete 1080x1440 portrait camera frame.
        assertEquals(0.815, flat.meanWidth() / 1080.0, 0.01)
        assertEquals(0.94, flat.height() / 1440.0, 0.01)
    }

    @Test
    fun flatTargetStartsAtTheNinetyFourPercentHeightPlan() {
        listOf(
            1080.0 to 1766.0, // folded portrait viewport
            2076.0 to 1550.0, // unfolded landscape viewport above controls
        ).forEach { (width, height) ->
            val viewport = GuideOverlayGeometry.visibleCameraBounds(width, height)
            val flat = GuideOverlayGeometry.targetQuad(Archetype.FLAT, width, height)

            assertEquals(0.94, flat.height() / viewport.height, 0.001)
            assertHasVisibleBorder(flat, viewport)
        }
    }

    @Test
    fun everyGuideCornerStaysInTheVisibleCameraImageWithABorder() {
        listOf(
            1080.0 to 1766.0, // folded portrait
            2076.0 to 1550.0, // unfolded landscape
            2364.0 to 1200.0, // unexpected landscape camera viewport
        ).forEach { (width, height) ->
            val viewport = GuideOverlayGeometry.visibleCameraBounds(width, height)
            Archetype.entries.forEach { archetype ->
                val target = GuideOverlayGeometry.targetQuad(archetype, width, height)
                assertHasVisibleBorder(target, viewport)
                assertTrue(target.isConvex(), "$archetype target must remain convex")
            }
        }
    }

    @Test
    fun fitCenterBoundsPreservePortraitAndLandscapeCameraAspect() {
        val portrait = GuideOverlayGeometry.visibleCameraBounds(1080.0, 1766.0)
        assertEquals(1080.0, portrait.width, 0.001)
        assertEquals(1440.0, portrait.height, 0.001)
        assertEquals(163.0, portrait.top, 0.001)

        val landscape = GuideOverlayGeometry.visibleCameraBounds(2076.0, 1550.0)
        assertEquals(2066.666, landscape.width, 0.01)
        assertEquals(1550.0, landscape.height, 0.001)
        assertEquals(4.666, landscape.left, 0.01)
    }

    @Test
    fun unfoldedFlatTargetKeepsPortraitComicShapeAndSideMargins() {
        val width = 2076.0
        // Capture controls own the lower portion of the unfolded display;
        // this is the dedicated landscape camera viewport above them.
        val height = 1550.0

        val flat = GuideOverlayGeometry.targetQuad(Archetype.FLAT, width, height)

        assertEquals(0.65, flat.meanWidth() / flat.height(), 0.001)
        assertTrue(flat.meanWidth() < width * 0.50)
        assertEquals(width / 2.0, flat.corners.sumOf { it.x } / 4.0, 0.001)
        assertTrue(flat.bottomLeft.y <= height)
    }

    @Test
    fun targetAlignmentRejectsRectanglesOutsideTheGuide() {
        val width = 1080.0
        val height = 2400.0
        val target = GuideOverlayGeometry.targetQuad(Archetype.FLAT, width, height)
        val centered = LiveGuideFrame(
            sourceWidth = width.toInt(),
            sourceHeight = height.toInt(),
            quad = target,
        )
        assertTrue(
            GuideOverlayGeometry.isAlignedWithTarget(Archetype.FLAT, centered, width, height),
        )

        val laptopInCorner = centered.copy(
            quad = SyntheticQuads.flat(
                widthPx = 600.0,
                heightPx = 900.0,
                cx = 900.0,
                cy = 1850.0,
            ),
        )
        assertTrue(
            !GuideOverlayGeometry.isAlignedWithTarget(
                Archetype.FLAT,
                laptopInCorner,
                width,
                height,
            ),
        )
    }

    @Test
    fun targetAlignmentRejectsSmallCenteredRectangles() {
        val width = 1080.0
        val height = 2400.0
        val smallPaper = LiveGuideFrame(
            sourceWidth = width.toInt(),
            sourceHeight = height.toInt(),
            quad = SyntheticQuads.flat(
                widthPx = 260.0,
                heightPx = 500.0,
                cx = width / 2.0,
                cy = 900.0,
            ),
        )

        assertTrue(
            !GuideOverlayGeometry.isAlignedWithTarget(
                Archetype.FLAT,
                smallPaper,
                width,
                height,
            ),
        )
    }

    @Test
    fun targetAlignmentAcceptsUniformlyInsetCoverWithBackgroundMargin() {
        val width = 1080.0
        val height = 2400.0
        val target = GuideOverlayGeometry.targetQuad(Archetype.FLAT, width, height)
        val center = Pt(
            target.corners.sumOf { it.x } / 4.0,
            target.corners.sumOf { it.y } / 4.0,
        )
        val inset = Quad(
            target.corners.map { corner ->
                Pt(
                    center.x + (corner.x - center.x) * 0.90,
                    center.y + (corner.y - center.y) * 0.90,
                )
            },
        )

        assertTrue(
            GuideOverlayGeometry.isAlignedWithTarget(
                Archetype.FLAT,
                LiveGuideFrame(width.toInt(), height.toInt(), inset),
                width,
                height,
            ),
        )

        val evidence = GuideOverlayGeometry.targetRegistrationEvidence(
            Archetype.FLAT,
            LiveGuideFrame(width.toInt(), height.toInt(), inset),
            width,
            height,
        )
        assertTrue(evidence.aligned)
        assertEquals(0.90, evidence.widthRatio, 0.001)
        assertEquals(0.90, evidence.heightRatio, 0.001)
        assertEquals(0.0, evidence.maximumCornerErrorRatio, 0.001)
    }

    @Test
    fun targetAlignmentAcceptsSquareCoverWithNormalEraAspectVariation() {
        val width = 1080.0
        val height = 2400.0
        val target = GuideOverlayGeometry.targetQuad(Archetype.FLAT, width, height)
        val center = Pt(
            target.corners.sumOf { it.x } / 4.0,
            target.corners.sumOf { it.y } / 4.0,
        )
        val cover = Quad(
            target.corners.map { corner ->
                Pt(
                    center.x + (corner.x - center.x) * 0.96,
                    center.y + (corner.y - center.y) * 0.91,
                )
            },
        )

        assertTrue(
            GuideOverlayGeometry.isAlignedWithTarget(
                Archetype.FLAT,
                LiveGuideFrame(width.toInt(), height.toInt(), cover),
                width,
                height,
            ),
        )
    }

    @Test
    fun flatTargetAlignmentAcceptsMinorInPlaneRotation() {
        val width = 1080.0
        val height = 2400.0
        val target = GuideOverlayGeometry.targetQuad(Archetype.FLAT, width, height)
        val rolledCover = SyntheticQuads.flat(
            widthPx = target.meanWidth() * 0.90,
            heightPx = target.height() * 0.90,
            cx = width / 2.0,
            cy = target.corners.sumOf { it.y } / 4.0,
            rollDeg = 3.5,
        )

        assertTrue(
            GuideOverlayGeometry.isAlignedWithTarget(
                Archetype.FLAT,
                LiveGuideFrame(width.toInt(), height.toInt(), rolledCover),
                width,
                height,
            ),
        )
    }

    @Test
    fun targetAlignmentRejectsTrapezoidThatOnlyOccupiesTheGuide() {
        val width = 1080.0
        val height = 2400.0
        val target = GuideOverlayGeometry.targetQuad(Archetype.FLAT, width, height)
        val trapezoid = Quad(
            listOf(
                Pt(target.topLeft.x + 230.0, target.topLeft.y + 260.0),
                Pt(target.topRight.x - 10.0, target.topRight.y + 90.0),
                Pt(target.bottomRight.x - 20.0, target.bottomRight.y - 70.0),
                Pt(target.bottomLeft.x + 10.0, target.bottomLeft.y - 20.0),
            ),
        )

        assertTrue(
            !GuideOverlayGeometry.isAlignedWithTarget(
                Archetype.FLAT,
                LiveGuideFrame(width.toInt(), height.toInt(), trapezoid),
                width,
                height,
            ),
        )
        val evidence = GuideOverlayGeometry.targetRegistrationEvidence(
            Archetype.FLAT,
            LiveGuideFrame(width.toInt(), height.toInt(), trapezoid),
            width,
            height,
        )
        assertTrue(!evidence.aligned)
        assertTrue(evidence.maximumCornerErrorRatio > 0.12)
    }

    private fun assertHasVisibleBorder(
        target: Quad,
        viewport: GuideViewportBounds,
    ) {
        // A 1% edge margin is the minimum test floor. The target planning
        // values leave more than this on every edge, including trapezoids.
        val minimumXBorder = viewport.width * 0.01
        val minimumYBorder = viewport.height * 0.01
        val epsilon = 0.001
        assertTrue(
            target.corners.minOf { it.x } >= viewport.left + minimumXBorder - epsilon,
            "target must leave a left border",
        )
        assertTrue(
            target.corners.maxOf { it.x } <= viewport.right - minimumXBorder + epsilon,
            "target must leave a right border",
        )
        assertTrue(
            target.corners.minOf { it.y } >= viewport.top + minimumYBorder - epsilon,
            "target must leave a top border",
        )
        assertTrue(
            target.corners.maxOf { it.y } <= viewport.bottom - minimumYBorder + epsilon,
            "target must leave a bottom border",
        )
    }
}
