package com.comicgrader.app.detection

// Pure-Kotlin geometry core for quad framing detection. No Android framework
// dependencies: everything here runs in plain JVM unit tests against
// synthetic quads generated at known angles.

data class Pt(val x: Double, val y: Double)

/**
 * A detected book outline as four corners ordered top-left, top-right,
 * bottom-right, bottom-left in image coordinates.
 */
data class Quad(val corners: List<Pt>) {
    init {
        require(corners.size == 4) { "quad needs exactly 4 corners" }
    }

    val topLeft: Pt get() = corners[0]
    val topRight: Pt get() = corners[1]
    val bottomRight: Pt get() = corners[2]
    val bottomLeft: Pt get() = corners[3]

    fun topWidth(): Double = dist(topLeft, topRight)
    fun bottomWidth(): Double = dist(bottomLeft, bottomRight)
    fun meanWidth(): Double = (topWidth() + bottomWidth()) / 2.0
    fun leftHeight(): Double = dist(topLeft, bottomLeft)
    fun rightHeight(): Double = dist(topRight, bottomRight)
    fun height(): Double = (leftHeight() + rightHeight()) / 2.0

    /** Signed angle of the top edge from horizontal, degrees. Positive = rolled clockwise. */
    fun rollDeg(): Double =
        Math.toDegrees(Math.atan2(topRight.y - topLeft.y, topRight.x - topLeft.x))

    /** Symmetric taper of the horizontal edges: 0 for a rectangle, grows with trapezoid shape. */
    fun taper(): Double {
        val near = maxOf(topWidth(), bottomWidth())
        if (near <= 0.0) return 0.0
        return (near - minOf(topWidth(), bottomWidth())) / near
    }

    /** Taper of the side edges; used when the spine is the near edge. */
    fun sideTaper(): Double {
        val near = maxOf(leftHeight(), rightHeight())
        if (near <= 0.0) return 0.0
        return (near - minOf(leftHeight(), rightHeight())) / near
    }

    /** Strongest perspective cue regardless of which book edge is nearest. */
    fun perspectiveTaper(): Double = maxOf(taper(), sideTaper())

    fun area(): Double {
        var sum = 0.0
        for (i in corners.indices) {
            val a = corners[i]
            val b = corners[(i + 1) % corners.size]
            sum += a.x * b.y - b.x * a.y
        }
        return Math.abs(sum) / 2.0
    }

    fun isConvex(): Boolean {
        var sign = 0
        for (i in corners.indices) {
            val p0 = corners[(i + corners.size - 1) % corners.size]
            val p1 = corners[i]
            val p2 = corners[(i + 1) % corners.size]
            val cross = (p1.x - p0.x) * (p2.y - p1.y) - (p1.y - p0.y) * (p2.x - p1.x)
            val s = if (cross > 0) 1 else if (cross < 0) -1 else 0
            if (s == 0) return false
            if (sign == 0) sign = s else if (s != sign) return false
        }
        return true
    }

    companion object {
        fun dist(a: Pt, b: Pt): Double {
            val dx = b.x - a.x
            val dy = b.y - a.y
            return Math.sqrt(dx * dx + dy * dy)
        }
    }
}

/** Synthetic frame generation for tests and for the detector contract. */
object SyntheticQuads {

    /**
     * A square-on rectangle at an optional roll, centred on [cx], [cy].
     */
    fun flat(
        widthPx: Double,
        heightPx: Double,
        cx: Double = 320.0,
        cy: Double = 240.0,
        rollDeg: Double = 0.0,
    ): Quad {
        val hw = widthPx / 2.0
        val hh = heightPx / 2.0
        val base = listOf(
            Pt(cx - hw, cy - hh),
            Pt(cx + hw, cy - hh),
            Pt(cx + hw, cy + hh),
            Pt(cx - hw, cy + hh),
        )
        return rotate(base, cx, cy, rollDeg)
    }

    /**
     * A trapezoid as produced by a rectangle rotated about its vertical axis by
     * [angleDeg] under weak perspective. The calibrated full-width is the mean
     * width that the same book measured square-on; the projected mean width is
     * fullWidth * cos(angle), split symmetrically into near/far edges.
     */
    fun angled(
        fullWidthPx: Double,
        heightPx: Double,
        angleDeg: Double,
        cx: Double = 320.0,
        cy: Double = 240.0,
        rollDeg: Double = 0.0,
    ): Quad {
        val meanW = fullWidthPx * Math.cos(Math.toRadians(angleDeg))
        // Split the taper across near and far edges symmetrically.
        val taperTotal = fullWidthPx * 0.5 * Math.sin(Math.toRadians(angleDeg))
        val top = meanW / 2.0 + taperTotal / 2.0
        val bottom = meanW / 2.0 - taperTotal / 2.0
        val hh = heightPx / 2.0
        val base = listOf(
            Pt(cx - top, cy - hh),
            Pt(cx + top, cy - hh),
            Pt(cx + bottom, cy + hh),
            Pt(cx - bottom, cy + hh),
        )
        return rotate(base, cx, cy, rollDeg)
    }

    private fun rotate(points: List<Pt>, cx: Double, cy: Double, deg: Double): Quad {
        if (deg == 0.0) return Quad(points)
        val r = Math.toRadians(deg)
        val cos = Math.cos(r)
        val sin = Math.sin(r)
        return Quad(
            points.map { p ->
                val dx = p.x - cx
                val dy = p.y - cy
                Pt(cx + dx * cos - dy * sin, cy + dx * sin + dy * cos)
            },
        )
    }
}
