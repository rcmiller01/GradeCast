package com.comicgrader.app.camera

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertSame

// Table tests for the runtime permission machine, including the don't-ask-again
// route (mobile/android/CLAUDE.md permissions section).
class CameraPermissionStateMachineTest {

    private val requested = CameraPermissionEvent.Requested
    private val granted = CameraPermissionEvent.Result(true, false)
    private val deniedWithRationale = CameraPermissionEvent.Result(false, true)
    private val deniedNoRationale = CameraPermissionEvent.Result(false, false)

    @Test
    fun firstRequestMovesToRequesting() {
        assertSame(
            CameraPermissionState.Requesting,
            CameraPermissionStateMachine.reduce(CameraPermissionState.NotRequested, requested),
        )
    }

    @Test
    fun grantFromAnyAskableState() {
        listOf(CameraPermissionState.NotRequested, CameraPermissionState.Requesting).forEach { s ->
            assertSame(
                CameraPermissionState.Granted,
                CameraPermissionStateMachine.reduce(s, granted),
            )
        }
    }

    @Test
    fun firstDenialShowsRationaleNextTime() {
        val next = CameraPermissionStateMachine.reduce(
            CameraPermissionStateMachine.reduce(CameraPermissionState.Requesting, deniedWithRationale),
            requested,
        )
        assertEquals(CameraPermissionState.Requesting, next)
    }

    @Test
    fun denialCountAccumulates() {
        var s: CameraPermissionState = CameraPermissionState.Requesting
        s = CameraPermissionStateMachine.reduce(s, deniedWithRationale)
        s = CameraPermissionStateMachine.reduce(s, deniedWithRationale)
        assertEquals(CameraPermissionState.DeniedRationale(2), s)
    }

    @Test
    fun secondDenialWithoutRationaleIsPermanentDenial() {
        // First denial: rationale still shows, system dialog will appear again.
        var s: CameraPermissionState = CameraPermissionStateMachine.reduce(
            CameraPermissionState.Requesting,
            deniedWithRationale,
        )
        // Second denial with shouldShowRequestPermissionRationale == false means
        // the system stopped showing the dialog: don't-ask-again.
        s = CameraPermissionStateMachine.reduce(
            s,
            CameraPermissionEvent.Result(false, false),
        )
        assertEquals(CameraPermissionState.PermanentlyDenied, s)
    }

    @Test
    fun permanentDenialNeverReissuesTheLauncher() {
        val next = CameraPermissionStateMachine.reduce(
            CameraPermissionState.PermanentlyDenied,
            requested,
        )
        assertEquals(CameraPermissionState.PermanentlyDenied, next)
    }

    @Test
    fun settingsReturnWithGrantRecovers() {
        val next = CameraPermissionStateMachine.reduce(
            CameraPermissionState.PermanentlyDenied,
            CameraPermissionEvent.SettingsReturned(true),
        )
        assertEquals(CameraPermissionState.Granted, next)
    }

    @Test
    fun settingsReturnStillDeniedStaysPermanentlyDenied() {
        val next = CameraPermissionStateMachine.reduce(
            CameraPermissionState.PermanentlyDenied,
            CameraPermissionEvent.SettingsReturned(false),
        )
        assertEquals(CameraPermissionState.PermanentlyDenied, next)
    }
}
