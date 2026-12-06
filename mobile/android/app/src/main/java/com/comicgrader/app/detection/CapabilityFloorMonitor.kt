package com.comicgrader.app.detection

// Capability floor: low-end devices cannot sustain per-frame quad analysis.
// Sustained slow frames trip the floor; guidance degrades to a banner and the
// shutter goes manual-only (android/CLAUDE.md device variance rule).

class CapabilityFloorMonitor(
    private val windowFrames: Int = 10,
    private val slowFrameThresholdMs: Double = 50.0,
    private val minSlowFramesInWindow: Int = 8,
) {
    private val recent = ArrayDeque<Double>()

    /**
     * Feed one frame's processing duration. Returns true while the floor is
     * active (sustained slow frames), meaning reduced guidance and manual
     * shutter only.
     */
    fun onFrameDuration(durationMs: Double): Boolean {
        if (durationMs > 0) {
            recent.addLast(durationMs)
            while (recent.size > windowFrames) recent.removeFirst()
        }
        return isActive()
    }

    fun isActive(): Boolean =
        recent.size >= windowFrames &&
            recent.count { it > slowFrameThresholdMs } >= minSlowFramesInWindow

    fun reset() = recent.clear()
}
