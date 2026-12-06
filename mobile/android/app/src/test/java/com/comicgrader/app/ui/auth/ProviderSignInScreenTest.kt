package com.comicgrader.app.ui.auth

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.auth.AccountRefused
import com.comicgrader.app.auth.LegalDocument
import com.comicgrader.app.auth.LegalDocuments
import com.comicgrader.app.auth.SignUpConsent
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

/**
 * Continue with Google and Continue with Apple (M5b): shown only when the server turns them on, on the sign-in
 * and the sign-up screen; and the step a new provider account goes through when the server answers
 * `signup_required` (the invite code, the terms and privacy agreement, and the training choice).
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class ProviderSignInScreenTest {
    @get:Rule
    val compose = createComposeRule()

    private val legal = LegalDocuments(ready = true, documents = listOf(
        LegalDocument("terms", "Terms of Use", "t1", "final"),
        LegalDocument("privacy", "Privacy Notice", "p1", "final"),
    ))

    @Test
    fun theProviderButtonsAreHiddenWhenTheServerHasNotTurnedThemOn() {
        compose.setContent {
            ComicGraderTheme {
                SignInScreen(onSignIn = { _, _ -> }, onSignUp = {}, onForgotPassword = { "" }, onResendLink = { "" })
            }
        }
        compose.onNodeWithText("Continue with Google").assertDoesNotExist()
        compose.onNodeWithText("Continue with Apple").assertDoesNotExist()
    }

    @Test
    fun eachButtonIsShownWhenItsProviderIsOnAndStartsItsSignIn() {
        val started = mutableListOf<String>()
        compose.setContent {
            ComicGraderTheme {
                SignInScreen(onSignIn = { _, _ -> }, onSignUp = {}, onForgotPassword = { "" }, onResendLink = { "" },
                    onGoogle = { started += "google" }, onApple = null)
            }
        }
        compose.onNodeWithText("Continue with Apple").assertDoesNotExist()
        compose.onNodeWithText("Continue with Google").performScrollTo().performClick()
        assertEquals(listOf("google"), started)
    }

    @Test
    fun theSignUpScreenOffersTheProvidersToo() {
        val started = mutableListOf<String>()
        compose.setContent {
            ComicGraderTheme {
                SignUpScreen(legal = legal, onCreate = { _, _, _, _ -> "" }, onOpenDocument = {}, onBackToSignIn = {},
                    onGoogle = { started += "google" }, onApple = { started += "apple" })
            }
        }
        compose.onNodeWithText("Continue with Apple").performScrollTo().performClick()
        compose.onNodeWithText("Continue with Google").performScrollTo().performClick()
        assertEquals(listOf("apple", "google"), started)
    }

    @Test
    fun aProviderRefusalIsShownInTheServersWords() {
        compose.setContent {
            ComicGraderTheme {
                SignInScreen(onSignIn = { _, _ -> }, onSignUp = {}, onForgotPassword = { "" }, onResendLink = { "" },
                    onGoogle = {}, providerMessage = "That sign-in could not be checked. Try again.")
            }
        }
        compose.onNodeWithText("That sign-in could not be checked. Try again.").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun signupRequiredAsksForTheInviteCodeAndTheTermsThenContinues() {
        val sent = mutableListOf<Pair<String, SignUpConsent>>()
        compose.setContent {
            ComicGraderTheme {
                ProviderSignUpScreen(
                    legal = legal,
                    email = "sam@example.com",
                    message = "Enter your invite code to create an account.",
                    onContinue = { code, consent -> sent += code to consent },
                    onOpenDocument = {},
                    onCancel = {},
                )
            }
        }
        compose.onNodeWithText("sam@example.com", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Enter your invite code to create an account.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Read the Terms of Use").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Create account").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Invite code").performTextInput(" GC-ABCD ")
        compose.onNodeWithText("Create account").performScrollTo().assertIsNotEnabled()   // terms not yet accepted
        compose.onNodeWithText("I have read and accept the Terms of Use and the Privacy Notice.").performScrollTo().performClick()
        compose.onNodeWithText("Optional: let my photos", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Create account").performScrollTo().assertIsEnabled().performClick()
        compose.waitForIdle()
        assertEquals(listOf("GC-ABCD" to SignUpConsent("t1", "p1", trainingOptIn = true)), sent)
    }

    @Test
    fun aRefusedSignUpStepShowsTheServersWords() {
        compose.setContent {
            ComicGraderTheme {
                ProviderSignUpScreen(legal = legal, email = null, message = null,
                    onContinue = { _, _ -> throw AccountRefused("That invite code is not valid.") },
                    onOpenDocument = {}, onCancel = {})
            }
        }
        compose.onNodeWithText("Invite code").performTextInput("bad")
        compose.onNodeWithText("I have read and accept the Terms of Use and the Privacy Notice.").performScrollTo().performClick()
        compose.onNodeWithText("Create account").performScrollTo().performClick()
        compose.waitForIdle()
        compose.onNodeWithText("That invite code is not valid.").performScrollTo().assertIsDisplayed()
    }
}
