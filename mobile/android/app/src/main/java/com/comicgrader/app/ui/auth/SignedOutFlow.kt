package com.comicgrader.app.ui.auth

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import com.comicgrader.app.auth.AccountClient
import com.comicgrader.app.auth.AccountRefused
import com.comicgrader.app.auth.AuthStatus
import com.comicgrader.app.auth.LegalDocument
import com.comicgrader.app.auth.LegalDocumentText
import com.comicgrader.app.auth.LegalDocuments
import com.comicgrader.app.auth.ProviderAttempt
import com.comicgrader.app.auth.ProviderOutcome
import com.comicgrader.app.auth.ProviderSignUp
import kotlinx.coroutines.launch

/**
 * What the activity does for Google and Apple sign-in (M5b): Credential Manager, the Custom Tab, and sending an
 * attempt to the server. [send] finishes signing in itself when the server answers with tokens.
 */
interface ProviderSignInHost {
    /** Google's identity token for [clientId] with a fresh nonce; null when the person closed the sheet. */
    suspend fun googleToken(clientId: String): ProviderAttempt.Google?

    /** Opens the web app's hand-off page for Sign in with Apple; the code comes back through [SignedOutFlow]'s handoffReturn. */
    fun startApple()

    suspend fun send(attempt: ProviderAttempt, signUp: ProviderSignUp?): ProviderOutcome
}

/**
 * Before sign-in (alpha plan M4.1): the sign-in screen, the sign-up form with an invite code, and the two
 * legal documents read from the server. [notice] is shown once on the sign-in screen, for example after
 * the account was deleted.
 *
 * Google and Apple (M5b) are offered when /api/auth/status turns them on and [providers] is given. A sign-in with
 * no account behind it (409 `signup_required`) goes to the invite-code step and is then sent again unchanged.
 * [handoffReturn] is the Apple hand-off's code and verifier once the browser came back; [handoffError] says why a
 * return could not be used. Both are handed back with [onHandoffConsumed].
 */
@Composable
fun SignedOutFlow(
    account: AccountClient,
    onSignIn: suspend (email: String, password: String) -> Unit,
    notice: String? = null,
    providers: ProviderSignInHost? = null,
    handoffReturn: ProviderAttempt.Handoff? = null,
    handoffError: String? = null,
    onHandoffConsumed: () -> Unit = {},
) {
    var signingUp by rememberSaveable { mutableStateOf(false) }
    var reading by rememberSaveable { mutableStateOf<String?>(null) }
    var status by remember { mutableStateOf(AuthStatus()) }
    LaunchedEffect(Unit) { status = account.status() }

    // The attempt waiting on the invite-code step: memory only, the token or verifier never saved to disk.
    var pending by remember { mutableStateOf<Pair<ProviderAttempt, ProviderOutcome.SignUpRequired>?>(null) }
    var providerBusy by remember { mutableStateOf(false) }
    var providerMessage by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    suspend fun attempt(make: suspend () -> ProviderAttempt?) {
        providerBusy = true
        providerMessage = null
        try {
            val attempt = make() ?: return
            when (val outcome = providers!!.send(attempt, null)) {
                is ProviderOutcome.SignUpRequired -> pending = attempt to outcome
                is ProviderOutcome.SignedIn -> Unit
            }
        } catch (refusal: AccountRefused) {
            providerMessage = refusal.message
        } catch (_: Exception) {
            providerMessage = "That sign-in did not finish. Try again."
        } finally {
            providerBusy = false
        }
    }

    LaunchedEffect(handoffReturn, handoffError) {
        if (handoffError != null) {
            providerMessage = handoffError
            onHandoffConsumed()
        } else if (handoffReturn != null && providers != null) {
            // Launched outside this effect: handing the return back changes its key and would cancel it.
            scope.launch { attempt { handoffReturn } }
            onHandoffConsumed()
        }
    }

    val googleClientId = status.googleClientId()
    val onGoogle: (() -> Unit)? = if (providers != null && googleClientId != null) {
        { scope.launch { attempt { providers.googleToken(googleClientId) } } }
    } else null
    val onApple: (() -> Unit)? = if (providers != null && status.appleEnabled()) {
        { providerMessage = null; providers.startApple() }
    } else null

    val document = reading
    val waiting = pending
    // Paint the theme's background: without it the dark theme's light text sat on the window's white
    // (seen on Robert's Pixel, 13 Nov). Content starts below the status bar, as on every other screen.
    androidx.compose.foundation.layout.Box(
        androidx.compose.ui.Modifier.fillMaxSize()
            .background(androidx.compose.material3.MaterialTheme.colorScheme.background)
            .statusBarsPadding(),
    ) {
        when {
            document != null -> {
                var loaded by remember(document) { mutableStateOf<LegalDocumentText?>(null) }
                var error by remember(document) { mutableStateOf<String?>(null) }
                LaunchedEffect(document) {
                    try { loaded = account.legalDocument(document) } catch (refusal: AccountRefused) { error = refusal.message }
                }
                LegalDocumentScreen(title = loaded?.title ?: "", text = loaded?.text, error = error, onBack = { reading = null })
            }
            waiting != null && providers != null -> {
                var legal by remember { mutableStateOf<LegalDocuments?>(null) }
                var error by remember { mutableStateOf<String?>(null) }
                LaunchedEffect(Unit) {
                    try { legal = account.legal() } catch (refusal: AccountRefused) { error = refusal.message }
                }
                ProviderSignUpScreen(
                    legal = legal,
                    email = waiting.second.email,
                    message = waiting.second.message,
                    onContinue = { code, consent ->
                        val outcome = providers.send(waiting.first, ProviderSignUp(code, consent))
                        if (outcome is ProviderOutcome.SignUpRequired) throw AccountRefused(outcome.message)
                    },
                    onOpenDocument = { picked: LegalDocument -> reading = picked.name },
                    onCancel = { pending = null; signingUp = false },
                    loadError = error,
                )
            }
            signingUp -> {
                var legal by remember { mutableStateOf<LegalDocuments?>(null) }
                var error by remember { mutableStateOf<String?>(null) }
                LaunchedEffect(Unit) {
                    try { legal = account.legal() } catch (refusal: AccountRefused) { error = refusal.message }
                }
                SignUpScreen(
                    legal = legal,
                    onCreate = { email, password, code, consent ->
                        val outcome = account.register(email, password, code, consent)
                        outcome.message ?: "Account created. Follow the link we emailed you, then sign in."
                    },
                    onOpenDocument = { picked: LegalDocument -> reading = picked.name },
                    onBackToSignIn = { signingUp = false },
                    loadError = error,
                    onGoogle = onGoogle,
                    onApple = onApple,
                    providerMessage = providerMessage,
                    providerBusy = providerBusy,
                )
            }
            else -> SignInScreen(
                onSignIn = onSignIn,
                onSignUp = { signingUp = true },
                onForgotPassword = account::requestPasswordReset,
                onResendLink = account::resendVerification,
                supportEmail = status.supportEmail,
                notice = notice,
                onGoogle = onGoogle,
                onApple = onApple,
                providerMessage = providerMessage,
                providerBusy = providerBusy,
            )
        }
    }
}
