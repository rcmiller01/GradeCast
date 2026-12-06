package com.comicgrader.app.camera

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.provider.MediaStore
import android.widget.TextView
import android.widget.Button
import android.widget.LinearLayout
import androidx.activity.ComponentActivity
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.lifecycle.lifecycleScope
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** Normal Camera capture, followed by explicit selection of the original. */
class StockCameraActivity : ComponentActivity() {
    private val store by lazy { StockCameraRequestStore(filesDir) }
    private val picker = registerForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
        if (uri == null) {
            showChoice("No photo selected. Choose a suitable original, or take another photo.")
        } else lifecycleScope.launch {
            val result = withContext(Dispatchers.IO) { runCatching {
                requireNotNull(contentResolver.openInputStream(uri)).use {
                    store.selectOriginal(requireNotNull(intent.getStringExtra(TOKEN)), it)
                }
            } }
            result.onSuccess { finishCapture(true) }
                .onFailure { showChoice(it.message ?: "Could not read the selected original. Choose it again or retake.") }
        }
    }
    private val camera = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        try {
            store.cameraReturned(requireNotNull(intent.getStringExtra(TOKEN)))
            choosePhoto()
        } catch (error: Exception) { finishCapture(false, error.message) }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        savedInstanceState?.getString(TOKEN)?.let { intent.putExtra(TOKEN, it) }
        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(32, 64, 32, 32)
            addView(TextView(this@StockCameraActivity).apply {
                text = "Take your photo in Camera, then press Back to return here and select the original."
            })
            addView(Button(this@StockCameraActivity).apply {
                text = "Continue"
                setOnClickListener { resumeAttempt() }
            })
        })
        // Activity-result registration restores an outstanding Camera or picker launch.
        // Continue also recovers an interrupted selection without overwriting its original.
        if (savedInstanceState == null) resumeAttempt()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putString(TOKEN, intent.getStringExtra(TOKEN))
        super.onSaveInstanceState(outState)
    }

    private fun resumeAttempt() {
        try {
            val request = requireNotNull(store.read())
            require(request.token == intent.getStringExtra(TOKEN))
            if (request.state == "awaiting_selection") {
                if (File(request.path).exists()) finishCapture(true) else choosePhoto()
            } else { require(request.state == "awaiting_camera"); openCamera() }
        } catch (error: Exception) { finishCapture(false, error.message) }
    }

    private fun openCamera() {
        camera.launch(Intent(MediaStore.INTENT_ACTION_STILL_IMAGE_CAMERA))
    }
    private fun choosePhoto() {
        picker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
    }
    private fun showChoice(message: String) {
        if (isFinishing || isDestroyed) return
        AlertDialog.Builder(this).setTitle("Choose a photo").setMessage(message)
            .setPositiveButton("Choose photo") { _, _ -> choosePhoto() }
            .setNegativeButton("Retake") { _, _ ->
                try {
                    val old = requireNotNull(store.read())
                    require(old.token == intent.getStringExtra(TOKEN))
                    store.clear(old.token, "retake")
                    val fresh = store.begin(old.recordName, old.slotId,
                        File(filesDir, "captures/slot_selected_${old.slotId}_${System.currentTimeMillis()}.jpg"))
                    intent.putExtra(TOKEN, fresh.token)
                    openCamera()
                } catch (error: Exception) { finishCapture(false, error.message) }
            }
            .setNeutralButton("Cancel") { _, _ -> finishCapture(false) }
            .setCancelable(false).show()
    }
    private fun finishCapture(saved: Boolean, error: String? = null) {
        setResult(Activity.RESULT_OK, Intent().putExtra(TOKEN, intent.getStringExtra(TOKEN))
            .putExtra(SAVED, saved).putExtra(ERROR, error))
        finish()
    }
    companion object {
        const val TOKEN = "capture_request_token"
        const val SAVED = "capture_saved"
        const val ERROR = "capture_error"
    }
}
