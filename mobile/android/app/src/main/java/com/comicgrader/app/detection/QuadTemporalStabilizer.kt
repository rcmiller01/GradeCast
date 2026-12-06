package com.comicgrader.app.detection

import kotlin.math.hypot

data class StabilizedQuadEvidence(
    val quad: Quad,
    /** Largest raw corner displacement since the previous frame, normalized by cover width. */
    val maximumCornerMotionRatio: Double,
)

/**
 * Short rolling median for reliable four-edge detections.
 *
 * The live detector samples a coarse grid, so the same stationary cover can
 * jump by one grid cell and report large roll/taper changes. Median-filtering
 * each ordered corner removes those quantization outliers. The downstream
 * Ready hold is longer than this window, so stale geometry cannot complete a
 * hold after the user changes pose.
 */
class QuadTemporalStabilizer(
    private val windowSize: Int = 7,
) {
    private val history = ArrayDeque<Quad>()
    private var previousRawQuad: Quad? = null

    init {
        require(windowSize >= 3 && windowSize % 2 == 1) {
            "windowSize must be an odd number of at least 3"
        }
    }

    fun onReliableFrame(quad: Quad): Quad = onReliableFrameWithEvidence(quad).quad

    fun onReliableFrameWithEvidence(quad: Quad): StabilizedQuadEvidence {
        val normalizer = quad.meanWidth().coerceAtLeast(1.0)
        val maximumCornerMotionRatio = previousRawQuad?.corners
            ?.zip(quad.corners)
            ?.maxOf { (previous, current) ->
                hypot(current.x - previous.x, current.y - previous.y) / normalizer
            } ?: 0.0
        previousRawQuad = quad
        history.addLast(quad)
        while (history.size > windowSize) history.removeFirst()

        val stabilized = Quad(
            (0 until 4).map { cornerIndex ->
                Pt(
                    x = median(history.map { it.corners[cornerIndex].x }),
                    y = median(history.map { it.corners[cornerIndex].y }),
                )
            },
        )
        return StabilizedQuadEvidence(
            quad = stabilized.takeIf { it.isConvex() } ?: quad,
            maximumCornerMotionRatio = maximumCornerMotionRatio,
        )
    }

    fun reset() {
        history.clear()
        previousRawQuad = null
    }

    private fun median(values: List<Double>): Double {
        val sorted = values.sorted()
        return sorted[sorted.size / 2]
    }
}
