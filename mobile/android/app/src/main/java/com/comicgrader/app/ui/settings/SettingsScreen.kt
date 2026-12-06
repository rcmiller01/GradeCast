package com.comicgrader.app.ui.settings

import com.comicgrader.app.ui.theme.ThemePreference
import com.comicgrader.app.ui.theme.Slab
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.ui.semantics.Role
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * SettingsScreen - the real Settings destination (replaces the long-press
 * debug shortcut as the Settings tab's default surface).
 *
 * Mirrors mobile/CLAUDE.md destination "Settings": account, entitlement,
 * notifications, permissions. Each row opens its sub-screen (AccountScreens.kt,
 * alpha plan M4.1).
 *
 * The debug ConfigDebugScreen remains reachable via a long-press on the
 * "Permissions" row (debug builds only; gated by the caller).
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun SettingsScreen(
    onAccountClick: () -> Unit = {},
    onEntitlementClick: () -> Unit = {},
    onNotificationsClick: () -> Unit = {},
    onPermissionsClick: () -> Unit = {},
    onPermissionsLongPress: (() -> Unit)? = null,
    themePreference: ThemePreference = ThemePreference.SYSTEM,
    onThemePreferenceChange: (ThemePreference) -> Unit = {},
    /** Shown in debug builds only: the node decides the mode, a debug build may override it to test. */
    showCollectionSync: Boolean = false,
    /** The debug override; null means follow the node. */
    collectionSyncOverride: com.comicgrader.app.collection.sync.CollectionSyncMode? = null,
    onCollectionSyncOverrideChange: (com.comicgrader.app.collection.sync.CollectionSyncMode?) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(
                text = "SETTINGS",
                color = Slab.colors.accent,
                fontFamily = FontFamily.Monospace,
                fontSize = 12.sp,
                fontWeight = FontWeight.W500,
                letterSpacing = 1.sp,
            )
            Text(
                text = "Settings",
                style = MaterialTheme.typography.headlineLarge,
            )
        }

        AppearanceSection(themePreference, onThemePreferenceChange)
        if (showCollectionSync) CollectionSyncSection(collectionSyncOverride, onCollectionSyncOverrideChange)

        SettingsRow(
            initial = "A",
            title = "Account",
            summary = "Your sign-in, sign out, delete the account",
            onClick = onAccountClick,
        )
        SettingsRow(
            initial = "E",
            title = "Plan",
            summary = "Your tier and included books",
            onClick = onEntitlementClick,
        )
        SettingsRow(
            initial = "N",
            title = "Notifications",
            summary = "The email when a grade is ready",
            onClick = onNotificationsClick,
        )
        SettingsRow(
            initial = "P",
            title = "Permissions",
            summary = "Camera and notifications",
            onClick = onPermissionsClick,
            onLongClick = onPermissionsLongPress,
        )
    }
}


@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SettingsRow(
    initial: String,
    title: String,
    summary: String,
    onClick: () -> Unit,
    onLongClick: (() -> Unit)? = null,
) {
    val clickMod = if (onLongClick != null) {
        Modifier.combinedClickable(onClick = onClick, onLongClick = onLongClick)
    } else {
        Modifier.clickable(onClick = onClick)
    }
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(Slab.colors.surface)
            .then(clickMod)
            .padding(horizontal = 12.dp, vertical = 14.dp)
            .semantics { contentDescription = title },
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        // Monogram avatar (no icon dependency; matches the noir system).
        Text(
            text = initial,
            color = Slab.colors.accent,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.W600,
            fontSize = 16.sp,
            modifier = Modifier
                .size(32.dp)
                .clip(CircleShape)
                .background(Slab.colors.accent.copy(alpha = 0.12f)),
            textAlign = androidx.compose.ui.text.style.TextAlign.Center,
        )
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = title,
                color = MaterialTheme.colorScheme.onSurface,
                style = MaterialTheme.typography.titleMedium,
            )
            Text(
                text = summary,
                color = Slab.colors.textMuted,
                style = MaterialTheme.typography.bodySmall,
            )
        }
    }
}


/**
 * Settings -> Appearance: System (default, follows the device), Dark or Light. The choice is saved
 * on this device only and is not synced to the account.
 */
@Composable
internal fun AppearanceSection(
    selected: ThemePreference,
    onChange: (ThemePreference) -> Unit,
) {
    val colors = Slab.colors
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(colors.surface)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(text = "Appearance", style = MaterialTheme.typography.titleMedium)
        Text(
            text = "System follows your device. Dark or Light is remembered on this device only.",
            style = MaterialTheme.typography.bodySmall,
            color = colors.textMuted,
        )
        Row(
            modifier = Modifier.fillMaxWidth().selectableGroup(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            listOf(
                ThemePreference.SYSTEM to "System",
                ThemePreference.DARK to "Dark",
                ThemePreference.LIGHT to "Light",
            ).forEach { (value, label) ->
                val isSelected = value == selected
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .clip(RoundedCornerShape(8.dp))
                        .background(if (isSelected) colors.accentSubtle else colors.surfaceRaised)
                        .border(1.dp, if (isSelected) colors.accentBorder else colors.borderStrong, RoundedCornerShape(8.dp))
                        .selectable(selected = isSelected, role = Role.RadioButton, onClick = { onChange(value) })
                        .padding(vertical = 12.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(text = label, color = colors.textPrimary, style = MaterialTheme.typography.labelLarge)
                }
            }
        }
    }
}


/**
 * Collection sync (debug builds for now): Off keeps this device's own list, Read-only shows the node's
 * collection, Full will also let this device change it once the write update ships.
 */
@Composable
internal fun CollectionSyncSection(
    selected: com.comicgrader.app.collection.sync.CollectionSyncMode?,
    onChange: (com.comicgrader.app.collection.sync.CollectionSyncMode?) -> Unit,
) {
    val colors = Slab.colors
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(colors.surface)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(text = "Collection sync", style = MaterialTheme.typography.titleMedium)
        Text(
            text = "Debug builds only. The node decides this for your account; Server follows it. Off keeps this device's own list, Read-only shows your collection from the node, Full also lets this device change it.",
            style = MaterialTheme.typography.bodySmall,
            color = colors.textMuted,
        )
        Row(
            modifier = Modifier.fillMaxWidth().selectableGroup(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            listOf<Pair<com.comicgrader.app.collection.sync.CollectionSyncMode?, String>>(
                null to "Server",
                com.comicgrader.app.collection.sync.CollectionSyncMode.OFF to "Off",
                com.comicgrader.app.collection.sync.CollectionSyncMode.READ_ONLY to "Read-only",
                com.comicgrader.app.collection.sync.CollectionSyncMode.FULL to "Full",
            ).forEach { (value, label) ->
                val isSelected = value == selected
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .clip(RoundedCornerShape(8.dp))
                        .background(if (isSelected) colors.accentSubtle else colors.surfaceRaised)
                        .border(1.dp, if (isSelected) colors.accentBorder else colors.borderStrong, RoundedCornerShape(8.dp))
                        .selectable(selected = isSelected, role = Role.RadioButton, onClick = { onChange(value) })
                        .padding(vertical = 12.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(text = label, color = colors.textPrimary, style = MaterialTheme.typography.labelLarge)
                }
            }
        }
    }
}
