package com.comicgrader.app.ui.settings

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.compose.ui.platform.LocalLifecycleOwner
import com.comicgrader.app.auth.AccountClient
import com.comicgrader.app.auth.AccountRefused
import com.comicgrader.app.auth.Entitlement
import com.comicgrader.app.auth.ResultEmailChoice
import kotlinx.coroutines.launch

/** The four Settings rows (mobile/CLAUDE.md, destination "Settings"). */
enum class SettingsPage { ACCOUNT, PLAN, NOTIFICATIONS, PERMISSIONS }

/**
 * One Settings sub-screen, with what it loads from the server (alpha plan M4.1). [onSignedOutEverywhere]
 * and [onDeleted] run once the server agreed, with its message, and the app starts again at sign-in; only
 * deletion clears the phone's copy of the account (Robert, 13 Nov: "Keep the data on sign-out").
 */
@Composable
fun SettingsSubPage(
    page: SettingsPage,
    account: AccountClient,
    email: String?,
    onSignOut: suspend () -> Unit,
    onSignedOutEverywhere: (message: String) -> Unit,
    onDeleted: (message: String) -> Unit,
    permissions: () -> Pair<Boolean, Boolean?>,
    onOpenAppSettings: () -> Unit,
    onBack: () -> Unit,
) {
    when (page) {
        SettingsPage.ACCOUNT -> {
            // An account made through Google or Apple has no password and confirms deletion by typing DELETE.
            var hasPassword by remember { mutableStateOf(true) }
            LaunchedEffect(Unit) { hasPassword = account.hasPassword() }
            AccountScreen(
                email = email,
                hasPassword = hasPassword,
                onSignOut = onSignOut,
                onSignOutEverywhere = { onSignedOutEverywhere(account.signOutEverywhere()) },
                onDelete = { typed ->
                    (if (hasPassword) account.deleteAccount(typed) else account.deleteAccountConfirmed()).also(onDeleted)
                },
                onBack = onBack,
            )
        }
        SettingsPage.PLAN -> {
            var plan by remember { mutableStateOf<Entitlement?>(null) }
            var error by remember { mutableStateOf<String?>(null) }
            LaunchedEffect(Unit) {
                try { plan = account.entitlement() } catch (refusal: AccountRefused) { error = refusal.message }
            }
            PlanScreen(plan = plan, error = error, onBack = onBack)
        }
        SettingsPage.NOTIFICATIONS -> {
            var choice by remember { mutableStateOf<ResultEmailChoice?>(null) }
            var error by remember { mutableStateOf<String?>(null) }
            val scope = rememberCoroutineScope()
            LaunchedEffect(Unit) {
                try { choice = account.resultEmail() } catch (refusal: AccountRefused) { error = refusal.message }
            }
            NotificationsScreen(choice = choice, error = error, onChange = { wanted ->
                val before = choice
                choice = before?.copy(enabled = wanted)
                error = null
                scope.launch {
                    try { choice = account.setResultEmail(wanted) } catch (refusal: AccountRefused) {
                        choice = before
                        error = refusal.message
                    }
                }
            }, onBack = onBack)
        }
        SettingsPage.PERMISSIONS -> {
            // Read again each time the app comes back, for example from the system settings.
            var resumed by remember { mutableIntStateOf(0) }
            val owner = LocalLifecycleOwner.current
            DisposableEffect(owner) {
                val observer = LifecycleEventObserver { _, event -> if (event == Lifecycle.Event.ON_RESUME) resumed++ }
                owner.lifecycle.addObserver(observer)
                onDispose { owner.lifecycle.removeObserver(observer) }
            }
            val (camera, notifications) = remember(resumed) { permissions() }
            PermissionsScreen(cameraAllowed = camera, notificationsAllowed = notifications,
                onOpenAppSettings = onOpenAppSettings, onBack = onBack)
        }
    }
}
