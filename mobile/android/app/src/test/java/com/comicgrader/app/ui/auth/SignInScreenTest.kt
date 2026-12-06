package com.comicgrader.app.ui.auth

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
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
 * The sign-in screen (alpha plan M4.1): sign in, a way to the sign-up form, and the two emailed links
 * (password reset, and the confirmation link sent again), asked for by the address typed above.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SignInScreenTest {
    @get:Rule
    val compose = createComposeRule()

    @Test
    fun theEmailedLinksUseTheAddressTypedAndShowTheServersAnswer() {
        val asked = mutableListOf<String>()
        compose.setContent {
            ComicGraderTheme {
                SignInScreen(onSignIn = { _, _ -> }, onSignUp = {},
                    onForgotPassword = { email -> asked += "reset:$email"; "If that address has an account, a link is on its way." },
                    onResendLink = { email -> asked += "resend:$email"; "If that address is waiting, the link was sent again." })
            }
        }
        compose.onNodeWithText("Forgot password?").assertIsNotEnabled()            // no address typed yet
        compose.onNodeWithText("Email").performTextInput("sam@example.com")
        compose.onNodeWithText("Forgot password?").performScrollTo().performClick()
        compose.waitForIdle()
        compose.onNodeWithText("If that address has an account, a link is on its way.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Send the confirmation link again").performScrollTo().performClick()
        compose.waitForIdle()
        assertEquals(listOf("reset:sam@example.com", "resend:sam@example.com"), asked)
    }

    @Test
    fun aRefusedSignInSaysANewAccountMustFollowItsLinkFirst() {
        var opened = false
        compose.setContent {
            ComicGraderTheme {
                SignInScreen(onSignIn = { _, _ -> throw IllegalStateException("Login was not accepted") },
                    onSignUp = { opened = true }, onForgotPassword = { "" }, onResendLink = { "" })
            }
        }
        compose.onNodeWithText("Email").performTextInput("sam@example.com")
        compose.onNodeWithText("Password").performTextInput("wrong")
        compose.onNodeWithText("Sign in").performScrollTo().performClick()
        compose.waitForIdle()
        compose.onNodeWithText("emailed link", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Have an invite code? Create an account").performScrollTo().performClick()
        assertTrue(opened)
    }
}
