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
 * Sign-up with an invite code on Android (alpha plan M4.1, gap G18; Robert, 14 Oct: "Add sign-up to
 * both the web and Android apps"). As on the web: the code, an email, a password of 8 or more, and
 * the Terms of Use and Privacy Notice in force accepted by their versions; the training choice is off
 * unless turned on. While the documents are not final the form says sign-up is not open.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SignUpScreenTest {
    @get:Rule
    val compose = createComposeRule()

    private val final = LegalDocuments(ready = true, documents = listOf(
        LegalDocument("terms", "Terms of Use", "t-2026-12", "final"),
        LegalDocument("privacy", "Privacy Notice", "p-2026-12", "final")))

    @Test
    fun signUpWaitsForEveryFieldAndTheTermsThenSendsTheirVersions() {
        var sent: List<Any>? = null
        compose.setContent {
            ComicGraderTheme {
                SignUpScreen(legal = final, onCreate = { email, password, code, consent ->
                    sent = listOf(email, password, code, consent); "Account created. Follow the link we emailed you, then sign in."
                }, onOpenDocument = {}, onBackToSignIn = {})
            }
        }
        val create = compose.onNodeWithText("Create account")
        create.assertIsNotEnabled()
        compose.onNodeWithText("Invite code").performTextInput("GC-ABCD-EFGH-JKLM")
        compose.onNodeWithText("Email").performTextInput("sam@example.com")
        compose.onNodeWithText("Password (8 or more characters)").performTextInput("short")
        create.assertIsNotEnabled()
        compose.onNodeWithText("Password (8 or more characters)").performTextInput("-and-longer")
        create.assertIsNotEnabled()                                       // the terms are not accepted yet
        compose.onNodeWithText("I have read and accept the Terms of Use and the Privacy Notice.").performScrollTo().performClick()
        create.assertIsEnabled().performScrollTo().performClick()
        compose.waitForIdle()
        assertEquals(listOf("sam@example.com", "short-and-longer", "GC-ABCD-EFGH-JKLM",
            SignUpConsent("t-2026-12", "p-2026-12", trainingOptIn = false)), sent)
        compose.onNodeWithText("Account created. Follow the link we emailed you, then sign in.").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun whileTheDocumentsAreNotFinalSignUpSaysItIsNotOpen() {
        compose.setContent {
            ComicGraderTheme {
                SignUpScreen(legal = final.copy(ready = false), onCreate = { _, _, _, _ -> "" },
                    onOpenDocument = {}, onBackToSignIn = {})
            }
        }
        compose.onNodeWithText("Sign-up is not open yet.", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Create account").assertIsNotEnabled()
    }

    @Test
    fun aRefusalIsShownInTheServersWords() {
        compose.setContent {
            ComicGraderTheme {
                SignUpScreen(legal = final, onCreate = { _, _, _, _ ->
                    throw com.comicgrader.app.auth.AccountRefused("This invite code is not valid. Ask for a new one.")
                }, onOpenDocument = {}, onBackToSignIn = {})
            }
        }
        compose.onNodeWithText("Invite code").performTextInput("GC-AAAA-BBBB-CCCC")
        compose.onNodeWithText("Email").performTextInput("sam@example.com")
        compose.onNodeWithText("Password (8 or more characters)").performTextInput("Sam-pass-123")
        compose.onNodeWithText("I have read and accept the Terms of Use and the Privacy Notice.").performScrollTo().performClick()
        compose.onNodeWithText("Create account").performScrollTo().performClick()
        compose.waitForIdle()
        compose.onNodeWithText("This invite code is not valid. Ask for a new one.").performScrollTo().assertIsDisplayed()
    }
}
