package com.comicgrader.app.ui.capture

import android.graphics.Bitmap
import android.graphics.Color
import android.media.ExifInterface
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File
import java.security.MessageDigest
import kotlin.test.assertEquals
import kotlin.test.assertTrue

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SelectedPhotoThumbnailTest {
    @get:Rule val composeRule = createComposeRule()
    private lateinit var renderedView: android.view.View

    private fun renderedCenter(label: String): Int {
        val bounds = composeRule.onNodeWithContentDescription("$label photo").fetchSemanticsNode().boundsInRoot
        return composeRule.runOnIdle {
            val bitmap = Bitmap.createBitmap(renderedView.width, renderedView.height, Bitmap.Config.ARGB_8888)
            renderedView.draw(android.graphics.Canvas(bitmap))
            val pixel = bitmap.getPixel(bounds.center.x.toInt(), bounds.center.y.toInt())
            bitmap.recycle()
            pixel
        }
    }

    private fun photograph(first: Int, second: Int = first, width: Int = 160, height: Int = 80, orientation: Int = 1): File {
        val file = File.createTempFile("synthetic_thumbnail_", ".jpg")
        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        for (y in 0 until height) for (x in 0 until width) bitmap.setPixel(x, y, if (x < width / 2) first else second)
        file.outputStream().use { bitmap.compress(Bitmap.CompressFormat.JPEG, 100, it) }
        bitmap.recycle()
        ExifInterface(file.path).apply { setAttribute(ExifInterface.TAG_ORIENTATION, orientation.toString()); saveAttributes() }
        return file
    }

    private fun hash(file: File) = MessageDigest.getInstance("SHA-256").digest(file.readBytes()).toList()
    private fun nearColor(actual: Int, expected: Int) {
        assertTrue(kotlin.math.abs(Color.red(actual) - Color.red(expected)) < 20)
        assertTrue(kotlin.math.abs(Color.green(actual) - Color.green(expected)) < 20)
        assertTrue(kotlin.math.abs(Color.blue(actual) - Color.blue(expected)) < 20)
    }
    private fun awaitImage(label: String) = composeRule.waitUntil(5_000) {
        composeRule.onAllNodesWithContentDescription("$label photo").fetchSemanticsNodes().size == 1
    }

    @Test fun exifRotationAndMirrorMoveDistinctPixelsWithoutChangingOriginal() {
        val rotated = photograph(Color.RED, Color.BLUE, orientation = ExifInterface.ORIENTATION_ROTATE_90)
        val mirrored = photograph(Color.RED, Color.BLUE, orientation = ExifInterface.ORIENTATION_FLIP_HORIZONTAL)
        try {
            for ((file, rotate) in listOf(rotated to true, mirrored to false)) {
                val before = hash(file)
                val bitmap = checkNotNull(loadCapturedBitmap(file.path, maxDimension = 128))
                if (rotate) {
                    assertTrue(bitmap.height > bitmap.width)
                    nearColor(bitmap.getPixel(bitmap.width / 2, bitmap.height / 4), Color.RED)
                    nearColor(bitmap.getPixel(bitmap.width / 2, bitmap.height * 3 / 4), Color.BLUE)
                } else {
                    nearColor(bitmap.getPixel(bitmap.width / 4, bitmap.height / 2), Color.BLUE)
                    nearColor(bitmap.getPixel(bitmap.width * 3 / 4, bitmap.height / 2), Color.RED)
                }
                assertEquals(before, hash(file)); bitmap.recycle()
            }
        } finally { rotated.delete(); mirrored.delete() }
    }

    @Test fun largeJpegDecodeIsBoundedForThumbnail() {
        val file = photograph(Color.GREEN, width = 2048, height = 1536)
        try {
            val bitmap = checkNotNull(loadCapturedBitmap(file.path, maxDimension = 128))
            assertTrue(maxOf(bitmap.width, bitmap.height) < 256)
            nearColor(bitmap.getPixel(bitmap.width / 2, bitmap.height / 2), Color.GREEN)
            bitmap.recycle()
        } finally { file.delete() }
    }

    @Test fun currentPathRendersActualDifferentPhotosAndClearsOnMissingPath() {
        val red = photograph(Color.RED)
        val blue = photograph(Color.BLUE)
        val path = mutableStateOf<String?>(red.path)
        try {
            composeRule.setContent { renderedView = androidx.compose.ui.platform.LocalView.current; ComicGraderTheme { SelectedPhotoThumbnail(path.value, "front flat", Modifier.size(48.dp)) } }
            awaitImage("front flat")
            nearColor(renderedCenter("front flat"), Color.RED)
            composeRule.runOnIdle { path.value = blue.path }
            awaitImage("front flat")
            nearColor(renderedCenter("front flat"), Color.BLUE)
            composeRule.runOnIdle { path.value = null }
            composeRule.waitUntil(5_000) { composeRule.onAllNodesWithContentDescription("front flat photo unavailable").fetchSemanticsNodes().size == 1 }
            assertEquals(0, composeRule.onAllNodesWithContentDescription("front flat photo").fetchSemanticsNodes().size)
        } finally { red.delete(); blue.delete() }
    }
    @Test fun pendingRetakeClearsOldPixelsAndCancelledDecodeCannotReplaceNewPhoto() {
        val red = photograph(Color.RED)
        val blue = photograph(Color.BLUE)
        val green = photograph(Color.GREEN)
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val finished = java.util.concurrent.CountDownLatch(1)
        val offMain = java.util.concurrent.atomic.AtomicBoolean(true)
        val path = mutableStateOf<String?>(red.path)
        try {
            composeRule.setContent {
                renderedView = androidx.compose.ui.platform.LocalView.current
                ComicGraderTheme {
                    SelectedPhotoThumbnail(path.value, "back flat", Modifier.size(48.dp), decode = { selected ->
                        if (android.os.Looper.myLooper() == android.os.Looper.getMainLooper()) offMain.set(false)
                        if (selected == blue.path) {
                            entered.countDown()
                            check(release.await(5, java.util.concurrent.TimeUnit.SECONDS))
                        }
                        val bitmap = loadCapturedBitmap(selected, maxDimension = 128)
                        if (selected == blue.path) finished.countDown()
                        bitmap
                    })
                }
            }
            awaitImage("back flat")
            composeRule.runOnIdle { path.value = blue.path }
            composeRule.waitForIdle()
            composeRule.waitUntil(5_000) { entered.count == 0L }
            assertEquals(0, composeRule.onAllNodesWithContentDescription("back flat photo").fetchSemanticsNodes().size)
            assertEquals(1, composeRule.onAllNodesWithContentDescription("back flat photo loading").fetchSemanticsNodes().size)
            composeRule.runOnIdle { path.value = green.path }
            awaitImage("back flat")
            release.countDown()
            composeRule.waitUntil(5_000) { finished.count == 0L }
            composeRule.waitForIdle()
            nearColor(renderedCenter("back flat"), Color.GREEN)
            assertTrue(offMain.get())
        } finally { release.countDown(); red.delete(); blue.delete(); green.delete() }
    }

}
