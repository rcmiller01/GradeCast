package com.comicgrader.app.camera

import org.junit.Assert.*
import org.junit.Test

class CameraBindingScopeTest {
    @Test fun lateProviderCallbackCannotBindADisposedPreview() {
        val owner = CameraBindingScope()
        owner.dispose()
        owner.bind({ fail("nothing was acquired") }) { fail("stale callback must not bind") }
    }

    @Test fun releaseIsIdempotentAndOnlyUnbindsItsOwnGraph() {
        val old = CameraBindingScope()
        val current = CameraBindingScope()
        var oldReleases = 0
        var currentReleases = 0
        old.bind({ oldReleases++ }) {}
        current.bind({ currentReleases++ }) {}
        old.dispose()
        old.dispose()
        assertEquals(1, oldReleases)
        assertEquals(0, currentReleases)
        current.dispose()
        assertEquals(1, currentReleases)
    }

    @Test fun failedBindReleasesPartialResourcesExactlyOnce() {
        val owner = CameraBindingScope()
        var releases = 0
        val failure = IllegalStateException("binding failed")
        try {
            owner.bind({ releases++ }) { throw failure }
            fail("binding error must propagate")
        } catch (actual: IllegalStateException) {
            assertSame(failure, actual)
        }
        owner.dispose()
        assertEquals(1, releases)
    }
}
