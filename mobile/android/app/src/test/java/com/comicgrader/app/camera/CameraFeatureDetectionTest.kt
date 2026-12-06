package com.comicgrader.app.camera

import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class CameraFeatureDetectionTest {

    @Test
    fun fullSupportWhenAeLockAndCompensationRangeAndAfPresent() {
        assertTrue(
            CameraFeatureDetection.decide(
                aeLockAvailable = true,
                aeCompensationRange = -3 to 3,
                afModes = intArrayOf(1, 4),
            ).manualExposureAvailable,
        )
    }

    @Test
    fun zeroCompensationRangeMeansNoManualExposure() {
        assertFalse(
            CameraFeatureDetection.decide(true, 0 to 0, intArrayOf(4))
                .manualExposureAvailable,
        )
    }

    @Test
    fun missingAeLockDegradesManualExposure() {
        assertFalse(
            CameraFeatureDetection.decide(null, -3 to 3, intArrayOf(4))
                .manualExposureAvailable,
        )
    }

    @Test
    fun noAfModesDegradesFocusLock() {
        assertFalse(
            CameraFeatureDetection.decide(false, null, null).focusLockAvailable,
        )
    }

    @Test
    fun continuousPictureAfGivesFocusLock() {
        assertTrue(
            CameraFeatureDetection.decide(false, null, intArrayOf(4)).focusLockAvailable,
        )
    }
}
