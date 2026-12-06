package com.comicgrader.app.camera

// Feature detection for the Camera2 capabilities the capture pipeline wants:
// manual exposure control and focus lock. Devices differ enormously and the
// rule (android/CLAUDE.md) is: never assume, feature-detect, degrade where
// absent. The pure decision lives here so it is unit-testable; the thin
// CameraManager reader is in [Camera2CapabilityReader].

import android.hardware.camera2.CameraCharacteristics

data class CameraFeatureSupport(
    val manualExposureAvailable: Boolean,
    val focusLockAvailable: Boolean,
)

object CameraFeatureDetection {

    /**
     * Decides capability from raw characteristics values so tests never touch
     * a camera.
     *
     * Manual exposure is considered available when AE lock is offered AND an
     * exposure compensation range wider than [0, 0] exists (i.e. the user can
     * actually bias exposure). Focus lock requires AF lock support; devices
     * with fixed-focus or external-trigger-only AF degrade to no lock affordance.
     */
    fun decide(
        aeLockAvailable: Boolean?,
        aeCompensationRange: Pair<Int, Int>?,
        afModes: IntArray?,
    ): CameraFeatureSupport {
        val compensationUsable = aeCompensationRange != null &&
            (aeCompensationRange.first != 0 || aeCompensationRange.second != 0)
        return CameraFeatureSupport(
            manualExposureAvailable = aeLockAvailable == true && compensationUsable,
            focusLockAvailable = afModes != null && (
                android.hardware.camera2.CameraMetadata.CONTROL_AF_MODE_AUTO in afModes ||
                    android.hardware.camera2.CameraMetadata.CONTROL_AF_MODE_CONTINUOUS_PICTURE in afModes
                ),
        )
    }
}

// Thin device-side reader. Hardware behavior itself is out of unit scope;
// this only lifts characteristics into the pure decider.
class Camera2CapabilityReader {

    fun read(cameraId: String, characteristics: CameraCharacteristics): CameraFeatureSupport =
        CameraFeatureDetection.decide(
            aeLockAvailable = characteristics.get(CameraCharacteristics.CONTROL_AE_LOCK_AVAILABLE),
            aeCompensationRange = characteristics.get(
                CameraCharacteristics.CONTROL_AE_COMPENSATION_RANGE,
            )?.let { it.lower to it.upper },
            afModes = characteristics.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES),
        )
}
