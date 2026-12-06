package com.comicgrader.app.ui.settings

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

/**
 * Settings > Account on Android (alpha plan M4.1, gaps G3 and G4): who is signed in, sign out, sign
 * out everywhere, and deleting the account with its password (Play requires deletion in the app).
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class AccountScreenTest {
    @get:Rule
    val compose = createComposeRule()

    @Test
    fun signOutAndSignOutEverywhereAreThere() {
        val calls = mutableListOf<String>()
        compose.setContent {
            ComicGraderTheme {
                AccountScreen(email = "sam@example.com", onSignOut = { calls += "out" },
                    onSignOutEverywhere = { calls += "everywhere" }, onDelete = { "" }, onBack = {})
            }
        }
        compose.onNodeWithText("sam@example.com").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Sign out").performScrollTo().performClick()
        compose.onNodeWithText("Sign out everywhere").performScrollTo().performClick()
        compose.waitForIdle()
        assertEquals(listOf("out", "everywhere"), calls)
    }

    @Test
    fun deletingNeedsThePasswordAndSaysWhatGoes() {
        var deletedWith: String? = null
        compose.setContent {
            ComicGraderTheme {
                AccountScreen(email = "sam@example.com", onSignOut = {}, onSignOutEverywhere = {},
                    onDelete = { password -> deletedWith = password; "Your account and everything in it have been deleted." },
                    onBack = {})
            }
        }
        compose.onNodeWithText("Delete account").performScrollTo().performClick()
        compose.onNodeWithText("your comics, photos and grades", substring = true).performScrollTo().assertIsDisplayed()
        val confirm = compose.onNodeWithText("Delete my account")
        confirm.assertIsNotEnabled()
        compose.onNodeWithText("Password").performTextInput("Sam-pass-123")
        confirm.assertIsEnabled().performScrollTo().performClick()
        compose.waitForIdle()
        assertEquals("Sam-pass-123", deletedWith)
    }

    @Test
    fun anAccountWithoutAPasswordTypesDeleteInstead() {
        var deletedWith: String? = null
        compose.setContent {
            ComicGraderTheme {
                AccountScreen(email = "sam@example.com", hasPassword = false, onSignOut = {}, onSignOutEverywhere = {},
                    onDelete = { typed -> deletedWith = typed; "Your account and everything in it have been deleted." },
                    onBack = {})
            }
        }
        compose.onNodeWithText("Delete account").performScrollTo().performClick()
        compose.onNodeWithText("your comics, photos and grades", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Password").assertDoesNotExist()
        val confirm = compose.onNodeWithText("Delete my account")
        confirm.assertIsNotEnabled()
        compose.onNodeWithText("Type DELETE").performTextInput("delete")
        confirm.assertIsNotEnabled()
        compose.onNodeWithText("Type DELETE").performTextClearance()
        compose.onNodeWithText("Type DELETE").performTextInput("DELETE")
        confirm.assertIsEnabled().performScrollTo().performClick()
        compose.waitForIdle()
        assertEquals("DELETE", deletedWith)
    }

    @Test
    fun aWrongPasswordIsShownAndNothingIsDeleted() {
        var tries = 0
        compose.setContent {
            ComicGraderTheme {
                AccountScreen(email = "sam@example.com", onSignOut = {}, onSignOutEverywhere = {},
                    onDelete = { tries++; throw com.comicgrader.app.auth.AccountRefused("That password is not right.") },
                    onBack = {})
            }
        }
        compose.onNodeWithText("Delete account").performScrollTo().performClick()
        compose.onNodeWithText("Password").performTextInput("nope")
        compose.onNodeWithText("Delete my account").performScrollTo().performClick()
        compose.waitForIdle()
        compose.onNodeWithText("That password is not right.").performScrollTo().assertIsDisplayed()
        assertTrue(tries == 1)
    }
}
