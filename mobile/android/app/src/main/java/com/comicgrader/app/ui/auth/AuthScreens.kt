package com.comicgrader.app.ui.auth

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.comicgrader.app.auth.AccountRefused
import com.comicgrader.app.auth.LegalDocument
import com.comicgrader.app.auth.LegalDocuments
import com.comicgrader.app.auth.SignUpConsent
import com.comicgrader.app.ui.theme.Slab
import kotlinx.coroutines.launch

/** The password rule the server enforces at sign-up (Robert, 10 Nov: at least 8 characters). */
const val MIN_PASSWORD_LENGTH = 8

/**
 * Sign in (alpha plan M4.1). The two emailed links are asked for by the address typed in the Email field:
 * a password reset, and the confirmation link a new account must follow before its first sign-in. Both
 * links are opened in a browser; the server's answer never says whether the address has an account.
 */
@Composable
fun SignInScreen(
    onSignIn: suspend (email: String, password: String) -> Unit,
    onSignUp: () -> Unit,
    onForgotPassword: suspend (email: String) -> String,
    onResendLink: suspend (email: String) -> String,
    supportEmail: String? = null,
    /** Shown until the next action, for example "Your account and everything in it have been deleted." */
    notice: String? = null,
    /** Continue with Google / Apple (M5b): null hides the button, as when the server has not turned it on. */
    onGoogle: (() -> Unit)? = null,
    onApple: (() -> Unit)? = null,
    /** What the last Google or Apple attempt came to, in the server's words when it gave any. */
    providerMessage: String? = null,
    /** A Google or Apple sign-in is under way. */
    providerBusy: Boolean = false,
) {
    var email by rememberSaveable { mutableStateOf("") }
    // Never put the account password into Android's saved-instance state.
    var password by remember { mutableStateOf("") }
    var busy by rememberSaveable { mutableStateOf(false) }
    var message by rememberSaveable { mutableStateOf(notice) }
    val scope = rememberCoroutineScope()
    val hasEmail = email.isNotBlank()

    fun run(action: suspend () -> String?) {
        scope.launch {
            busy = true
            message = null
            message = try {
                action()
            } catch (refusal: AccountRefused) {
                refusal.message
            } catch (_: Exception) {
                "Sign-in was not accepted. Check the email and password. A new account must follow the emailed link before it can sign in."
            } finally {
                busy = false
            }
        }
    }

    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp, Alignment.CenterVertically),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text("Sign in to GradeCast", style = MaterialTheme.typography.headlineSmall)
        OutlinedTextField(
            value = email,
            onValueChange = { email = it },
            label = { Text("Email") },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = password,
            onValueChange = { password = it },
            label = { Text("Password") },
            visualTransformation = PasswordVisualTransformation(),
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
            modifier = Modifier.fillMaxWidth(),
        )
        Button(
            onClick = { run { onSignIn(email.trim(), password); null } },
            enabled = hasEmail && password.isNotBlank() && !busy,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(if (busy) "Working..." else "Sign in")
        }
        message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        ProviderButtons(onGoogle = onGoogle, onApple = onApple, enabled = !busy && !providerBusy, message = providerMessage)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(onClick = { run { onForgotPassword(email.trim()) } }, enabled = hasEmail && !busy) {
                Text("Forgot password?")
            }
            TextButton(onClick = { run { onResendLink(email.trim()) } }, enabled = hasEmail && !busy) {
                Text("Send the confirmation link again")
            }
        }
        TextButton(onClick = onSignUp, enabled = !busy) { Text("Have an invite code? Create an account") }
        supportEmail?.let {
            Text("Help: $it", style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted)
        }
    }
}

/**
 * Sign up with an invite code (alpha plan M4.1, gap G18), as on the web: the code, an email, a password
 * of 8 or more, and the Terms of Use and the Privacy Notice in force accepted by their versions. The
 * training choice is off unless turned on. While the documents are not final ([LegalDocuments.ready] is
 * false) sign-up is not open. [legal] is null while it loads. [onCreate] returns the server's message.
 */
@Composable
fun SignUpScreen(
    legal: LegalDocuments?,
    onCreate: suspend (email: String, password: String, code: String, consent: SignUpConsent) -> String,
    onOpenDocument: (LegalDocument) -> Unit,
    onBackToSignIn: () -> Unit,
    loadError: String? = null,
    /** Continue with Google / Apple (M5b): a new account made that way asks for the invite code afterwards. */
    onGoogle: (() -> Unit)? = null,
    onApple: (() -> Unit)? = null,
    providerMessage: String? = null,
    providerBusy: Boolean = false,
) {
    var code by rememberSaveable { mutableStateOf("") }
    var email by rememberSaveable { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var accepted by rememberSaveable { mutableStateOf(false) }
    var training by rememberSaveable { mutableStateOf(false) }
    var busy by rememberSaveable { mutableStateOf(false) }
    var created by rememberSaveable { mutableStateOf(false) }
    var message by rememberSaveable { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val terms = legal?.documents?.firstOrNull { it.name == "terms" }
    val privacy = legal?.documents?.firstOrNull { it.name == "privacy" }
    val open = legal?.ready == true && terms != null && privacy != null
    val complete = code.isNotBlank() && email.isNotBlank() && password.length >= MIN_PASSWORD_LENGTH && accepted

    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Join GradeCast", style = MaterialTheme.typography.headlineSmall)
        when {
            legal == null && loadError == null -> Text("Loading the terms...", color = Slab.colors.textMuted)
            loadError != null -> Text(loadError)
            !open -> Text(
                "Sign-up is not open yet. The Terms of Use and the Privacy Notice are still being finished.",
                color = Slab.colors.textMuted,
            )
        }
        if (created) {
            message?.let { Text(it, style = MaterialTheme.typography.bodyLarge) }
            Button(onClick = onBackToSignIn, modifier = Modifier.fillMaxWidth()) { Text("Back to sign in") }
        } else {
            OutlinedTextField(
                value = code, onValueChange = { code = it }, label = { Text("Invite code") }, singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = email, onValueChange = { email = it }, label = { Text("Email") }, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email), modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = password, onValueChange = { password = it }, label = { Text("Password (8 or more characters)") },
                visualTransformation = PasswordVisualTransformation(), singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), modifier = Modifier.fillMaxWidth(),
            )
            ConsentFields(
                terms = terms, privacy = privacy, onOpenDocument = onOpenDocument,
                accepted = accepted, onAccepted = { accepted = it },
                training = training, onTraining = { training = it },
            )
            Button(
                onClick = {
                    scope.launch {
                        busy = true
                        message = null
                        try {
                            message = onCreate(email.trim(), password, code.trim(),
                                SignUpConsent(terms!!.version, privacy!!.version, trainingOptIn = training))
                            created = true
                        } catch (refusal: AccountRefused) {
                            message = refusal.message
                        } catch (_: Exception) {
                            message = "The account was not created."
                        } finally {
                            busy = false
                        }
                    }
                },
                enabled = open && complete && !busy,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Create account")
            }
            message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
            ProviderButtons(onGoogle = onGoogle, onApple = onApple, enabled = !busy && !providerBusy, message = providerMessage)
            TextButton(onClick = onBackToSignIn, enabled = !busy) { Text("I already have an account") }
        }
    }
}

/**
 * Continue with Google and Continue with Apple (M5b), each shown only when the server turned its provider on
 * (a null callback). Secondary to the screen's own button: the screen keeps one primary action.
 */
@Composable
private fun ProviderButtons(onGoogle: (() -> Unit)?, onApple: (() -> Unit)?, enabled: Boolean, message: String?) {
    if (onGoogle == null && onApple == null) return
    Column(modifier = Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("or", style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted,
            modifier = Modifier.align(Alignment.CenterHorizontally))
        onGoogle?.let {
            OutlinedButton(onClick = it, enabled = enabled, modifier = Modifier.fillMaxWidth()) { Text("Continue with Google") }
        }
        onApple?.let {
            OutlinedButton(onClick = it, enabled = enabled, modifier = Modifier.fillMaxWidth()) { Text("Continue with Apple") }
        }
        message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
    }
}

/** The two documents to read, their acceptance, and the training choice: the sign-up form's own pieces and words. */
@Composable
private fun ConsentFields(
    terms: LegalDocument?,
    privacy: LegalDocument?,
    onOpenDocument: (LegalDocument) -> Unit,
    accepted: Boolean,
    onAccepted: (Boolean) -> Unit,
    training: Boolean,
    onTraining: (Boolean) -> Unit,
) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        terms?.let { document -> TextButton(onClick = { onOpenDocument(document) }) { Text("Read the ${document.title}") } }
        privacy?.let { document -> TextButton(onClick = { onOpenDocument(document) }) { Text("Read the ${document.title}") } }
    }
    CheckRow(
        checked = accepted,
        onChange = onAccepted,
        text = "I have read and accept the Terms of Use and the Privacy Notice.",
    )
    CheckRow(
        checked = training,
        onChange = onTraining,
        text = "Optional: let my photos and audit corrections be used to improve the detectors. You can change this later.",
    )
}

/**
 * A Google or Apple sign-in with no account behind it yet (409 `signup_required`, M5b): the invite code, the
 * Terms of Use and the Privacy Notice accepted by their versions, and the training choice, as on the sign-up form.
 * No email or password: the provider vouches for the address. [onContinue] sends the same sign-in again with them;
 * a refusal shows the server's words. [email] is the provider's address when it gave one.
 */
@Composable
fun ProviderSignUpScreen(
    legal: LegalDocuments?,
    email: String?,
    message: String?,
    onContinue: suspend (code: String, consent: SignUpConsent) -> Unit,
    onOpenDocument: (LegalDocument) -> Unit,
    onCancel: () -> Unit,
    loadError: String? = null,
) {
    var code by rememberSaveable { mutableStateOf("") }
    var accepted by rememberSaveable { mutableStateOf(false) }
    var training by rememberSaveable { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var refusal by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val terms = legal?.documents?.firstOrNull { it.name == "terms" }
    val privacy = legal?.documents?.firstOrNull { it.name == "privacy" }
    val open = legal?.ready == true && terms != null && privacy != null

    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Join GradeCast", style = MaterialTheme.typography.headlineSmall)
        email?.let { Text("Signing up as $it", style = MaterialTheme.typography.bodyLarge) }
        message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        when {
            legal == null && loadError == null -> Text("Loading the terms...", color = Slab.colors.textMuted)
            loadError != null -> Text(loadError)
            !open -> Text(
                "Sign-up is not open yet. The Terms of Use and the Privacy Notice are still being finished.",
                color = Slab.colors.textMuted,
            )
        }
        OutlinedTextField(
            value = code, onValueChange = { code = it }, label = { Text("Invite code") }, singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        ConsentFields(
            terms = terms, privacy = privacy, onOpenDocument = onOpenDocument,
            accepted = accepted, onAccepted = { accepted = it },
            training = training, onTraining = { training = it },
        )
        Button(
            onClick = {
                scope.launch {
                    busy = true
                    refusal = null
                    try {
                        onContinue(code.trim(), SignUpConsent(terms!!.version, privacy!!.version, trainingOptIn = training))
                    } catch (refused: AccountRefused) {
                        refusal = refused.message
                    } catch (_: Exception) {
                        refusal = "The account was not created."
                    } finally {
                        busy = false
                    }
                }
            },
            enabled = open && code.isNotBlank() && accepted && !busy,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(if (busy) "Working..." else "Create account")
        }
        refusal?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        TextButton(onClick = onCancel, enabled = !busy) { Text("Back to sign in") }
    }
}

@Composable
private fun CheckRow(checked: Boolean, onChange: (Boolean) -> Unit, text: String) {
    Row(
        modifier = Modifier.fillMaxWidth().toggleable(value = checked, role = Role.Checkbox, onValueChange = onChange),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Checkbox(checked = checked, onCheckedChange = null)
        Text(text, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
    }
}

/** One legal document's text, as the server serves it (GET /api/auth/legal/{name}). */
@Composable
fun LegalDocumentScreen(title: String, text: String?, error: String?, onBack: () -> Unit) {
    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        TextButton(onClick = onBack) { Text("Back") }
        Text(title, style = MaterialTheme.typography.headlineSmall)
        when {
            error != null -> Text(error)
            text == null -> Text("Loading...", color = Slab.colors.textMuted)
            else -> Text(text, style = MaterialTheme.typography.bodyMedium)
        }
    }
}
