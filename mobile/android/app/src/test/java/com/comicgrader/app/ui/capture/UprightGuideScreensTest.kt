package com.comicgrader.app.ui.capture

import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File

/**
 * Capture-screen renders for review: the default copy (flag off), the CAPTURE_UPRIGHT_GUIDE
 * copy (flag on) and the captured-photo review screen. A no-op unless UPRIGHT_GUIDE_SCREENS
 * names a folder.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34], qualifiers = "w360dp-h800dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class UprightGuideScreensTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun captureScreensForReview() {
        val dir = System.getenv("UPRIGHT_GUIDE_SCREENS")?.let(::File) ?: return
        dir.mkdirs()
        val fixture = UprightGuideTest()
        var current by mutableStateOf(fixture.slots.first())
        var flagOn by mutableStateOf(false)
        var reviewing by mutableStateOf(false)
        composeRule.setContent {
            val (id, archetype) = current
            ComicGraderTheme {
                Column(Modifier.width(360.dp)) {
                    Box(Modifier.fillMaxWidth().height(380.dp)) {
                        CaptureGuideOverlay(
                            archetype = archetype,
                            modifier = Modifier.fillMaxWidth().height(380.dp),
                            spineSide = instructionSpineSide(id, archetype),
                        )
                    }
                    androidx.compose.material3.Text(stockInstruction(archetype, id))
                    val state = fixture.state(id).let { s ->
                        if (!reviewing) s else s.copy(slots = s.slots.map {
                            if (it.slot.id == id) it.copy(capture = com.comicgrader.app.session.SlotCaptureState.Captured) else it
                        })
                    }
                    CaptureContent(
                        uiState = state,
                        guideText = guideWithUprightLine(UprightGuideTest.SERVED[id], id, enabled = flagOn),
                        onSlotSelected = {},
                        onShutter = {},
                    )
                }
            }
        }
        fun shoot(name: String) {
            composeRule.waitForIdle()
            val root: View = composeRule.activity.window.decorView
            val bitmap = Bitmap.createBitmap(root.width.coerceAtLeast(1), root.height.coerceAtLeast(1), Bitmap.Config.ARGB_8888)
            root.draw(Canvas(bitmap))
            File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        }
        for (on in listOf(false, true)) {
            flagOn = on
            fixture.slots.forEach { slot ->
                current = slot
                shoot("${slot.first}_flag_${if (on) "on" else "off"}")
            }
        }
        flagOn = false
        reviewing = true
        fixture.slots.forEach { slot ->
            current = slot
            shoot("${slot.first}_review")
        }
    }
}
