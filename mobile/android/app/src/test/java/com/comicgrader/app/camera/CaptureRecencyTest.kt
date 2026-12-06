package com.comicgrader.app.camera

import kotlin.test.*

class CaptureRecencyTest {
    private val launch = 1_800_000_000_500L
    @Test fun allowsExifSecondPrecisionAndOneHourBoundary() {
        assertNull(CaptureRecency.problem(launch, launch - 500, launch + 1000))
        assertNull(CaptureRecency.problem(launch, launch + 1000, launch + 1000 + CaptureRecency.MAX_AGE_MS))
    }
    @Test fun rejectsPriorAttemptEvenWhenLessThanAnHourOld() {
        assertNotNull(CaptureRecency.problem(launch, launch - 10_000, launch + 1000))
    }
    @Test fun checksExpiryAgainAtUpload() {
        val captured = launch + 1000
        assertNull(CaptureRecency.problem(launch, captured, captured + 1000))
        assertNotNull(CaptureRecency.problem(launch, captured, captured + CaptureRecency.MAX_AGE_MS + 1))
    }
    @Test fun rejectsMissingFutureAndClockRollback() {
        assertNotNull(CaptureRecency.problem(launch, null, launch + 1000))
        assertNotNull(CaptureRecency.problem(launch, launch + 10_000, launch + 1000))
        assertNotNull(CaptureRecency.problem(launch, launch, launch - 1))
    }
    @Test fun parsesOffsetAndRejectsInvalidDate() {
        val utc = CaptureRecency.parseExif("2026:09:11 20:00:00", "+00:00", 0)
        assertNotNull(utc)
        assertEquals(utc, CaptureRecency.parseExif("2026:09:11 16:00:00", "-04:00", 0))
        assertEquals(utc, CaptureRecency.parseExif("2026:09:11 16:00:00", null, -14400))
        assertNull(CaptureRecency.parseExif("2026:02:30 16:00:00", null, 0))
    }
}
