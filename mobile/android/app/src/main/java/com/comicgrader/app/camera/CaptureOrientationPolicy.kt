package com.comicgrader.app.camera

import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.content.pm.ActivityInfo
import android.view.Surface
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageCapture
import androidx.camera.core.Preview

/**
 * Holds the current screen orientation while framing. Fold posture can still
 * remeasure the activity; this policy only suppresses sensor-driven UI flips.
 */
class CaptureOrientationLock(private val activity: Activity) {
    private val previousPolicy = activity.requestedOrientation
    private var active = false
    private var appliedPolicy: Int? = null

    fun lock() {
        val policy = ActivityInfo.SCREEN_ORIENTATION_LOCKED
        if (active && appliedPolicy == policy) return
        activity.requestedOrientation = policy
        appliedPolicy = policy
        active = true
    }

    fun restore() {
        if (!active) return
        // Do not undo the request while Android is recreating the activity to
        // satisfy it. The recreated capture screen reapplies the slot policy.
        if (!activity.isChangingConfigurations && activity.requestedOrientation == appliedPolicy) {
            activity.requestedOrientation = previousPolicy
        }
        appliedPolicy = null
        active = false
    }
}

fun Context.findActivity(): Activity? {
    var current: Context? = this
    while (current is ContextWrapper) {
        if (current is Activity) return current
        current = current.baseContext
    }
    return current as? Activity
}

fun currentDisplayRotation(activity: Activity?): Int =
    activity?.windowManager?.defaultDisplay?.rotation ?: Surface.ROTATION_0

/** One target-rotation source for every CameraX use case bound to the preview. */
fun applyCameraTargetRotation(
    rotation: Int,
    preview: Preview,
    analysis: ImageAnalysis,
    imageCapture: ImageCapture,
) {
    require(rotation in setOf(
        Surface.ROTATION_0,
        Surface.ROTATION_90,
        Surface.ROTATION_180,
        Surface.ROTATION_270,
    )) { "unsupported display rotation $rotation" }
    preview.targetRotation = rotation
    analysis.targetRotation = rotation
    imageCapture.targetRotation = rotation
}
