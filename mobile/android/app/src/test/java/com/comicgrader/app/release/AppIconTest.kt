package com.comicgrader.app.release

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

/**
 * The installed app's name and icon (alpha plan M4.6, gap G21). Until real artwork exists the icon is the
 * stand-in GradeCast mark the web uses (decision 13, Robert, 12 Nov): "GC" in the wordmark's colours on the
 * dark background, made by mobile/android/scripts/make_stand_in_icon.py.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class AppIconTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()

    @Test
    fun theAppIsNamedGradeCastAndHasItsOwnIcon() {
        val info = context.applicationInfo
        // Debug builds say "GradeCast Dev" so the two installs can be told apart.
        assertTrue(context.packageManager.getApplicationLabel(info).toString().startsWith("GradeCast"))
        assertNotEquals(0, info.icon)
        assertEquals("ic_launcher", context.resources.getResourceEntryName(info.icon))
    }
}
