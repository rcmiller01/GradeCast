package com.comicgrader.app.camera

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.MediaStore
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import java.io.File
import kotlin.test.*
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class StockCameraActivityTest {
    private val context: Context get() = ApplicationProvider.getApplicationContext()
    @AfterTest fun cleanup() { File(context.filesDir, "stock_camera_requests").deleteRecursively() }

    @Test fun launchesNormalCameraThenPickerWithoutOutputUri() {
        val store = StockCameraRequestStore(context.filesDir)
        val request = store.begin("scan", "front_flat", File(context.filesDir, "captures/slot_front_flat_external.jpg"))
        val activity = Robolectric.buildActivity(StockCameraActivity::class.java,
            Intent(context, StockCameraActivity::class.java).putExtra(StockCameraActivity.TOKEN, request.token)).setup().get()
        val shadow = shadowOf(activity)
        val launched = assertNotNull(shadow.nextStartedActivityForResult)
        assertEquals(MediaStore.INTENT_ACTION_STILL_IMAGE_CAMERA, launched.intent.action)
        assertFalse(launched.intent.hasExtra(MediaStore.EXTRA_OUTPUT))
        shadow.receiveResult(launched.intent, Activity.RESULT_CANCELED, null)
        assertFalse(activity.isFinishing); assertNotNull(shadow.nextStartedActivityForResult)
        assertEquals("awaiting_selection", store.read()?.state)
        assertNotNull(store.read()?.cameraReturnedAtMs)
    }

    @Test fun suppliedPhotoEntryOpensPickerWithoutCameraAndCancellationKeepsSlotUnbound() {
        val store = StockCameraRequestStore(context.filesDir)
        val request = store.begin("scan", "front_flat",
            File(context.filesDir, "captures/slot_selected_direct.jpg"), suppliedPhoto = true)
        val activity = Robolectric.buildActivity(StockCameraActivity::class.java,
            Intent(context, StockCameraActivity::class.java).putExtra(StockCameraActivity.TOKEN, request.token)).setup().get()
        val shadow = shadowOf(activity)
        val launched = assertNotNull(shadow.nextStartedActivityForResult)
        assertNotEquals(MediaStore.INTENT_ACTION_STILL_IMAGE_CAMERA, launched.intent.action)
        assertNull(store.read()?.openedAtMs)
        assertNull(store.read()?.cameraReturnedAtMs)
        shadow.receiveResult(launched.intent, Activity.RESULT_CANCELED, null)
        val dialog = org.robolectric.shadows.ShadowAlertDialog.getLatestAlertDialog()
        dialog.getButton(android.app.AlertDialog.BUTTON_NEUTRAL).performClick()
        shadowOf(android.os.Looper.getMainLooper()).idle()
        assertTrue(activity.isFinishing)
        assertFalse(shadow.resultIntent.getBooleanExtra(StockCameraActivity.SAVED, true))
        assertFalse(File(request.path).exists())
    }

    @Test fun wrongRequestTokenNeverLaunchesCamera() {
        val store = StockCameraRequestStore(context.filesDir)
        store.begin("scan", "front_flat", File(context.filesDir, "captures/slot_front_flat_wrong.jpg"))
        val activity = Robolectric.buildActivity(StockCameraActivity::class.java,
            Intent(context, StockCameraActivity::class.java).putExtra(StockCameraActivity.TOKEN, "stale")).setup().get()
        assertNull(shadowOf(activity).nextStartedActivityForResult)
        assertFalse(shadowOf(activity).resultIntent.getBooleanExtra(StockCameraActivity.SAVED, true))
    }
}
