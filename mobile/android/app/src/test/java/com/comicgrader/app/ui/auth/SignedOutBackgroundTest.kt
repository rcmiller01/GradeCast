package com.comicgrader.app.ui.auth

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import androidx.activity.ComponentActivity
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.auth.AccountClient
import com.comicgrader.app.auth.InMemoryAuthTokenStore
import com.comicgrader.app.ui.theme.ComicGraderTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Found on Robert's Pixel, 13 Nov: the sign-in screen drew no background of its own, so the dark theme's
 * light text sat on the window's white and the heading and typed text were barely readable. The signed-out
 * screens paint the theme's background like every other screen.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SignedOutBackgroundTest {
    @get:Rule
    val compose = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun theSignInScreenPaintsTheDarkThemesBackground() {
        val server = MockWebServer()
        server.enqueue(MockResponse().setBody("""{"support_email":null}"""))
        server.start()
        compose.setContent {
            ComicGraderTheme(darkTheme = true) {
                SignedOutFlow(account = AccountClient(server.url("/").toString(), InMemoryAuthTokenStore()), onSignIn = { _, _ -> })
            }
        }
        compose.waitForIdle()
        val root = compose.activity.window.decorView
        val bitmap = Bitmap.createBitmap(root.width.coerceAtLeast(1), root.height.coerceAtLeast(1), Bitmap.Config.ARGB_8888)
        root.draw(Canvas(bitmap))
        server.shutdown()
        val corner = bitmap.getPixel(4, bitmap.height - 4)          // bottom left, away from every control
        val light = (0.2126f * Color.red(corner) + 0.7152f * Color.green(corner) + 0.0722f * Color.blue(corner)) / 255f
        assertTrue("the corner is light (#${Integer.toHexString(corner)}): no background was painted", light < 0.25f)
    }
}
