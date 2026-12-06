package com.comicgrader.app.ui.settings

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.comicgrader.app.auth.AccountRefused
import com.comicgrader.app.auth.Entitlement
import com.comicgrader.app.auth.ResultEmailChoice
import com.comicgrader.app.ui.theme.Slab
import kotlinx.coroutines.launch

/** A Settings sub-screen: Back, a title, then its cards. */
@Composable
private fun SettingsPage(title: String, onBack: () -> Unit, content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        TextButton(onClick = onBack) { Text("Back to Settings") }
        Text(title, style = MaterialTheme.typography.headlineMedium)
        content()
    }
}

@Composable
private fun Card(content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Slab.colors.surface).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
        content = content,
    )
}

/**
 * Settings > Account (alpha plan M4.1, gaps G3 and G4): who is signed in, sign out, sign out everywhere,
 * and deleting the account with its password. Play requires deletion inside the app; the web has the same
 * route. Deletion removes everything at once (Robert, 10 Nov). [onDelete] returns the server's message.
 * An account made through Google or Apple has no password ([hasPassword] false): the person types DELETE
 * instead, and [onDelete] gets that word.
 */
@Composable
fun AccountScreen(
    email: String?,
    hasPassword: Boolean = true,
    onSignOut: suspend () -> Unit,
    onSignOutEverywhere: suspend () -> Unit,
    onDelete: suspend (password: String) -> String,
    onBack: () -> Unit,
) {
    var deleting by rememberSaveable { mutableStateOf(false) }
    var password by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var message by rememberSaveable { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    fun run(action: suspend () -> String?) {
        scope.launch {
            busy = true
            message = null
            message = try {
                action()
            } catch (refusal: AccountRefused) {
                refusal.message
            } catch (_: Exception) {
                "That did not work. Check the connection and try again."
            } finally {
                busy = false
            }
        }
    }

    SettingsPage("Account", onBack) {
        Card {
            Text("Signed in as", style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted)
            Text(email ?: "this phone's account", style = MaterialTheme.typography.titleMedium)
            Button(onClick = { run { onSignOut(); null } }, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                Text("Sign out")
            }
            OutlinedButton(onClick = { run { onSignOutEverywhere(); null } }, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                Text("Sign out everywhere")
            }
            Text(
                "Sign out everywhere ends the sign-in on every phone and browser, this one included.",
                style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted,
            )
        }
        Card {
            OutlinedButton(
                onClick = { deleting = !deleting; password = "" },
                enabled = !busy,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(if (deleting) "Keep my account" else "Delete account", color = Slab.colors.danger)
            }
            if (deleting) {
                Text(
                    "This deletes your account and everything in it at once: your comics, photos and grades, your " +
                        "collection and wantlist, and your sign-in. It cannot be undone. Joining again later does " +
                        "not renew the included books.",
                    style = MaterialTheme.typography.bodyMedium,
                )
                if (hasPassword) {
                    OutlinedTextField(
                        value = password, onValueChange = { password = it }, label = { Text("Password") },
                        visualTransformation = PasswordVisualTransformation(), singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                } else {
                    Text(
                        "This account signs in with Google or Apple and has no password. Type DELETE to confirm.",
                        style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted,
                    )
                    OutlinedTextField(
                        value = password, onValueChange = { password = it }, label = { Text("Type DELETE") },
                        singleLine = true, modifier = Modifier.fillMaxWidth(),
                    )
                }
                Button(
                    onClick = { run { onDelete(password) } },
                    enabled = (if (hasPassword) password.isNotEmpty() else password == "DELETE") && !busy,
                    colors = ButtonDefaults.buttonColors(containerColor = Slab.colors.danger, contentColor = Slab.colors.onDanger),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Delete my account")
                }
            }
        }
        message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
    }
}

/**
 * Settings > Plan: the tier and the included books exactly as the server serves them
 * (GET /account-settings/entitlement), and whether the account's own model key is saved. Nothing about the
 * plan is compiled into the app (mobile/CLAUDE.md). The key itself is set up on the web.
 */
@Composable
fun PlanScreen(plan: Entitlement?, error: String?, onBack: () -> Unit) {
    SettingsPage("Plan", onBack) {
        when {
            error != null -> Text(error)
            plan == null -> Text("Loading...", color = Slab.colors.textMuted)
            else -> {
                Card {
                    Text("Tier", style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted)
                    Text(tierName(plan.tier), style = MaterialTheme.typography.titleLarge)
                    plan.tierExpiresAt?.let {
                        Text("Until ${it.take(10)}", style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace)
                    }
                }
                Card {
                    val books = plan.hostedBooks
                    when {
                        plan.operator -> Text("Owner account: no limits.")
                        books != null -> {
                            Text("${books.remaining} of ${books.granted} included books left", fontFamily = FontFamily.Monospace)
                            Text(
                                "Included books are graded on GradeCast's model key. After them, comics are graded on your own key.",
                                style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted,
                            )
                        }
                        else -> Text("No included books on this plan.")
                    }
                }
                plan.ownKey?.let { key ->
                    Card {
                        Text("Your OpenRouter key", style = MaterialTheme.typography.titleMedium)
                        if (key.configured) {
                            Text("Saved, ends in ${key.suffix.orEmpty()}", fontFamily = FontFamily.Monospace)
                        } else {
                            Text("No key saved. Keys are set up on the web, in Settings.")
                        }
                        key.message?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted) }
                    }
                }
            }
        }
    }
}

/** The served tier code in words: "pro_plus" reads "Pro plus". The code itself comes from the server. */
private fun tierName(tier: String): String =
    tier.replace('_', ' ').trim().replaceFirstChar { it.uppercase() }.ifEmpty { "Unknown" }

/**
 * Settings > Notifications: the "comic is ready" email (alpha plan M2.3, on unless turned off). The
 * choice is saved even when the server sends no email yet, and the screen says so.
 */
@Composable
fun NotificationsScreen(choice: ResultEmailChoice?, error: String?, onChange: (Boolean) -> Unit, onBack: () -> Unit) {
    SettingsPage("Notifications", onBack) {
        when {
            choice == null && error == null -> Text("Loading...", color = Slab.colors.textMuted)
            choice != null -> Card {
                Row(
                    modifier = Modifier.fillMaxWidth()
                        .toggleable(value = choice.enabled, role = Role.Switch, onValueChange = onChange),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Text("Email me when a comic's grade is ready", modifier = Modifier.weight(1f))
                    Switch(checked = choice.enabled, onCheckedChange = null)
                }
                if (!choice.available) {
                    Text(
                        "This server does not send emails yet. Your choice is kept for when it does.",
                        style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted,
                    )
                }
            }
        }
        error?.let { Text(it) }
    }
}

/**
 * Settings > Permissions. Shows each permission's state and links to the app's system settings; the
 * ask itself only ever happens in context, at first capture (mobile/android/CLAUDE.md). [notificationsAllowed]
 * is null below Android 13, where notifications need no permission.
 */
@Composable
fun PermissionsScreen(cameraAllowed: Boolean, notificationsAllowed: Boolean?, onOpenAppSettings: () -> Unit, onBack: () -> Unit) {
    SettingsPage("Permissions", onBack) {
        Card {
            Text(if (cameraAllowed) "Camera: allowed" else "Camera: not allowed")
            if (!cameraAllowed) {
                Text(
                    "The app asks for the camera when you first capture. If you said no, turn it on in the app's settings.",
                    style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted,
                )
            }
            notificationsAllowed?.let { Text(if (it) "Notifications: allowed" else "Notifications: not allowed") }
        }
        OutlinedButton(
            onClick = onOpenAppSettings,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("Open app settings")
        }
    }
}
