package com.comicgrader.app.ui.collection

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.PortfolioValue
import com.comicgrader.app.collection.displayName
import com.comicgrader.app.ui.theme.Slab
import com.comicgrader.app.ui.components.EmptyState
import com.comicgrader.app.ui.components.EmptyStateVariant

/**
 * CollectionDashboardScreen - portfolio dashboard surface.
 *
 * Mirrors impressable-pwa/src/routes/CollectionDashboardPage.tsx:
 *   - eyebrow ("COLLECTION / DASHBOARD") + heading + summary line
 *   - stat tiles: collection count and owned count
 *   - empty state when the collection is empty
 *
 * The items are whatever collection the screens read: the node's, synced to
 * this phone, or the device's own old list when sync is off for the account.
 * The value card sums the PriceCharting values the book pages show (GET
 * api/collection/market-values, 15 Nov) when the account sees them; otherwise
 * what the change feed serves as fmv_value, which the node sends empty while
 * prices are off (alpha plan M2.8).
 */
@Composable
fun CollectionDashboardScreen(
    items: List<CollectionItem>,
    modifier: Modifier = Modifier,
    onOpenItem: (String) -> Unit = {},
    /** PriceCharting values (15 Nov); null keeps the old collection-row prices. */
    marketValues: com.comicgrader.app.collection.sync.MarketValueRepository? = null,
) {
    val market by androidx.compose.runtime.produceState<Map<String, com.comicgrader.app.collection.sync.MarketValue>?>(null, marketValues, items.size) {
        value = marketValues?.values()
    }
    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(20.dp),
    ) {
        // Header
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(
                text = "COLLECTION / DASHBOARD",
                color = Slab.colors.accent,
                fontFamily = FontFamily.Monospace,
                fontSize = 12.sp,
                fontWeight = FontWeight.W500,
                letterSpacing = 1.sp,
            )
            Text(
                text = "Portfolio",
                style = MaterialTheme.typography.headlineLarge,
            )
            val totalValue = items.size // v1: no monetary value; count stands in
            Text(
                text = if (items.isEmpty()) "No comics yet." else "$totalValue comics in collection",
                color = Slab.colors.textSecondary,
                style = MaterialTheme.typography.bodyMedium,
            )
        }

        if (items.isEmpty()) {
            EmptyState(
                variant = EmptyStateVariant.COLLECTION,
                modifier = Modifier.fillMaxWidth(),
            )
            return@Column
        }

        val portfolio = PortfolioValue.of(items, market)
        if (portfolio == null) {
            Text(
                text = "Value history will appear when pricing is available.",
                color = Slab.colors.textSecondary,
                style = MaterialTheme.typography.bodyMedium,
            )
        } else {
            PortfolioValueCard(portfolio)
        }

        // Stat tiles
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            StatTile(
                label = "Comics",
                value = items.size.toString(),
                modifier = Modifier.weight(1f),
            )
            StatTile(
                label = "Owned",
                value = items.count { it.owned }.toString(),
                modifier = Modifier.weight(1f),
            )
        }

        // Recent acquisitions list (last 5, newest first)
        Text(
            text = "Recent",
            style = MaterialTheme.typography.titleMedium,
            color = MaterialTheme.colorScheme.onSurface,
        )
        items.sortedByDescending { it.acceptedAtEpochMs }.take(5).forEach { item ->
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(Slab.colors.surface)
                    .clickable(onClickLabel = "Open ${item.displayName}") { onOpenItem(item.id) }
                    .padding(12.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = item.displayName,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    Text(
                        text = item.provenanceDisplay,
                        style = MaterialTheme.typography.bodySmall,
                        color = Slab.colors.textMuted,
                    )
                }
                Text(
                    text = item.gradeStr,
                    style = MaterialTheme.typography.titleMedium.copy(fontFamily = FontFamily.Monospace),
                    color = MaterialTheme.colorScheme.onSurface,
                )
            }
        }
    }
}

@Composable
private fun StatTile(label: String, value: String, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(Slab.colors.surface)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(
            text = label,
            color = Slab.colors.textMuted,
            style = MaterialTheme.typography.bodySmall,
        )
        Text(
            text = value,
            style = MaterialTheme.typography.headlineMedium,
            color = MaterialTheme.colorScheme.onSurface,
        )
    }
}


/** The node's estimated value, how many comics it covers, and the age of the oldest price. */
@Composable
private fun PortfolioValueCard(value: PortfolioValue) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(Slab.colors.surface)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(
            text = "Estimated value",
            color = Slab.colors.textMuted,
            style = MaterialTheme.typography.bodyMedium,
        )
        if (value.priced == 0) {
            Text(
                text = "No prices yet",
                style = MaterialTheme.typography.headlineSmall,
                color = MaterialTheme.colorScheme.onSurface,
            )
        } else {
            Text(
                text = java.text.NumberFormat.getCurrencyInstance(java.util.Locale.US).format(value.total),
                style = MaterialTheme.typography.headlineSmall.copy(fontFamily = FontFamily.Monospace),
                color = MaterialTheme.colorScheme.onSurface,
            )
        }
        Text(
            text = value.coverageLabel(),
            color = Slab.colors.textSecondary,
            style = MaterialTheme.typography.bodySmall,
        )
        val oldest = value.pricesAsOf()
        if (oldest != null) {
            Text(
                text = oldest,
                color = Slab.colors.textMuted,
                style = MaterialTheme.typography.bodySmall,
            )
        }
    }
}
