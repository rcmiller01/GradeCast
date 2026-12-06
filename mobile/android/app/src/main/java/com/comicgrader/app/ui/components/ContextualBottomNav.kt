package com.comicgrader.app.ui.components

import com.comicgrader.app.ui.theme.Slab
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * One nav item. Mirrors the PWA ContextualBottomNav entry shape.
 */
data class ContextualNavItem(
    val label: String,
    val icon: ImageVector? = null,
    val selected: Boolean = false,
    val onClick: () -> Unit = {},
)

/**
 * ContextualBottomNav - per-section bottom navigation.
 *
 * Mirrors impressable-pwa/src/components/Layout/ContextualBottomNav.tsx:
 * the item set changes by section (Collection vs Scan). Active item uses
 * teal (the only action colour); idle items use TextSecondary. Icons are
 * optional (the PWA uses lucide; this port accepts ImageVector so callers
 * wire the Material icon set they ship).
 */
@Composable
fun ContextualBottomNav(
    items: List<ContextualNavItem>,
    modifier: Modifier = Modifier,
) {
    NavigationBar(
        modifier = modifier
            .fillMaxWidth()
            .semantics { contentDescription = "Section navigation" },
        containerColor = MaterialTheme.colorScheme.surface,
        contentColor = Slab.colors.textSecondary,
    ) {
        items.forEach { item ->
            NavigationBarItem(
                selected = item.selected,
                onClick = item.onClick,
                icon = {
                    if (item.icon != null) {
                        Icon(item.icon, contentDescription = item.label, modifier = Modifier.size(20.dp))
                    }
                },
                label = {
                    Text(
                        text = item.label,
                        fontSize = 9.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        fontWeight = if (item.selected) FontWeight.W700 else FontWeight.W400,
                    )
                },
                colors = NavigationBarItemDefaults.colors(
                    selectedIconColor = MaterialTheme.colorScheme.primary,
                    selectedTextColor = MaterialTheme.colorScheme.primary,
                    indicatorColor = MaterialTheme.colorScheme.surfaceVariant,
                    unselectedIconColor = Slab.colors.textSecondary,
                    unselectedTextColor = Slab.colors.textMuted,
                ),
            )
        }
    }
}
