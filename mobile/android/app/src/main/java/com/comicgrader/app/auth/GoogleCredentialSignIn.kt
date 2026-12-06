package com.comicgrader.app.auth

import android.app.Activity
import androidx.credentials.CredentialManager
import androidx.credentials.CustomCredential
import androidx.credentials.GetCredentialRequest
import androidx.credentials.exceptions.GetCredentialCancellationException
import androidx.credentials.exceptions.GetCredentialException
import androidx.credentials.exceptions.NoCredentialException
import com.google.android.libraries.identity.googleid.GetSignInWithGoogleOption
import com.google.android.libraries.identity.googleid.GoogleIdTokenCredential
import com.google.android.libraries.identity.googleid.GoogleIdTokenParsingException
import java.security.SecureRandom

/**
 * Continue with Google (M5b contract): Credential Manager's Sign in with Google sheet, asking for an ID token whose
 * audience is the web client id the server serves in /api/auth/status (`serverClientId`), with a fresh random
 * nonce. The token carries the raw nonce, and the server compares it with the one sent beside it.
 */
class GoogleCredentialSignIn(
    private val activity: Activity,
    private val random: SecureRandom = SecureRandom(),
) {
    /** The token and its nonce, or null when the person closed the sheet. Anything else throws [AccountRefused]. */
    suspend fun token(serverClientId: String): ProviderAttempt.Google? {
        val nonce = ProviderHandoff.newVerifier(random)
        val option = GetSignInWithGoogleOption.Builder(serverClientId).setNonce(nonce).build()
        val request = GetCredentialRequest.Builder().addCredentialOption(option).build()
        val credential = try {
            CredentialManager.create(activity).getCredential(activity, request).credential
        } catch (_: GetCredentialCancellationException) {
            return null
        } catch (_: NoCredentialException) {
            throw AccountRefused("No Google account is set up on this phone. Add one in the phone's settings, or sign in another way.")
        } catch (_: GetCredentialException) {
            throw AccountRefused("Google sign-in did not finish. Try again.")
        }
        if (credential !is CustomCredential || credential.type != GoogleIdTokenCredential.TYPE_GOOGLE_ID_TOKEN_CREDENTIAL) {
            throw AccountRefused("Google did not return a sign-in. Try again.")
        }
        val google = try {
            GoogleIdTokenCredential.createFrom(credential.data)
        } catch (_: GoogleIdTokenParsingException) {
            throw AccountRefused("Google did not return a sign-in. Try again.")
        }
        return ProviderAttempt.Google(idToken = google.idToken, nonce = nonce)
    }
}
