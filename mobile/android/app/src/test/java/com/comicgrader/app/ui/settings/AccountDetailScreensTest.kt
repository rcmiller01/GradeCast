package com.comicgrader.app.ui.settings

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.auth.Entitlement
import com.comicgrader.app.auth.HostedBooks
import com.comicgrader.app.auth.OwnKeyStatus
import com.comicgrader.app.auth.ResultEmailChoice
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

/**
 * The other Settings rows on Android (alpha plan M4.1): the plan as the server serves it, the "comic is
 * ready" email, and the permissions with a way to the app's system settings (the ask itself only ever
 * happens in context, at first capture).
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class AccountDetailScreensTest {
    @get:Rule
    val compose = createComposeRule()

    @Test
    fun thePlanShowsTheServedTierAndTheIncludedBooksLeft() {
        compose.setContent {
            ComicGraderTheme {
                PlanScreen(plan = Entitlement(tier = "free", hostedBooks = HostedBooks(granted = 10, used = 3, remaining = 7),
                    ownKey = OwnKeyStatus(configured = true, suffix = "9f3a", usable = true, message = "Your key works.")),
                    error = null, onBack = {})
            }
        }
        compose.onNodeWithText("Free").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("7 of 10 included books left").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("ends in 9f3a", substring = true).performScrollTo().assertIsDisplayed()
    }

    @Test
    fun theOwnersPlanHasNoLimits() {
        compose.setContent {
            ComicGraderTheme { PlanScreen(plan = Entitlement(tier = "pro_plus", operator = true), error = null, onBack = {}) }
        }
        compose.onNodeWithText("no limits", substring = true).performScrollTo().assertIsDisplayed()
    }

    @Test
    fun theReadyEmailCanBeTurnedOffAndSaysWhenTheServerSendsNone() {
        val changes = mutableListOf<Boolean>()
        compose.setContent {
            ComicGraderTheme {
                NotificationsScreen(choice = ResultEmailChoice(enabled = true, available = true), error = null,
                    onChange = { changes += it }, onBack = {})
            }
        }
        compose.onNodeWithText("Email me when a comic's grade is ready").assertIsOn().performScrollTo().performClick()
        assertEquals(listOf(false), changes)
    }

    @Test
    fun withoutAMailServiceTheChoiceIsKeptButSaysSo() {
        compose.setContent {
            ComicGraderTheme {
                NotificationsScreen(choice = ResultEmailChoice(enabled = false, available = false), error = null,
                    onChange = {}, onBack = {})
            }
        }
        compose.onNodeWithText("Email me when a comic's grade is ready").assertIsOff()
        compose.onNodeWithText("does not send emails yet", substring = true).performScrollTo().assertIsDisplayed()
    }

    @Test
    fun permissionsShowTheirStateAndOpenTheAppsSettings() {
        var opened = false
        compose.setContent {
            ComicGraderTheme {
                PermissionsScreen(cameraAllowed = false, notificationsAllowed = true,
                    onOpenAppSettings = { opened = true }, onBack = {})
            }
        }
        compose.onNodeWithText("Camera: not allowed").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Notifications: allowed").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Open app settings").performScrollTo().performClick()
        assertTrue(opened)
    }
}
