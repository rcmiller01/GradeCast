package com.comicgrader.app.ui.collection

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.comicgrader.app.collection.MarketChart
import com.comicgrader.app.collection.MarketValueText
import com.comicgrader.app.collection.sync.MarketValueAnswer
import com.comicgrader.app.collection.sync.MarketValueRepository
import com.comicgrader.app.collection.sync.MarketValueResult
import com.comicgrader.app.ui.theme.Slab
import kotlinx.coroutines.launch

/**
 * A comic's market value from PriceCharting on its book page (Robert, 15 Nov: "now do pricecharting on the phone
 * apps"). The web's card (impressable-pwa/src/components/MarketValueCard.tsx) without the pick: the value, the matched
 * PriceCharting comic, the value chart and "Get today's prices". Which PriceCharting comic is the owner's is picked on
 * the web. An account the node does not show values to sees no card at all, nor does one whose value cannot be read.
 */
@Composable
fun MarketValueCard(itemId: String, repository: MarketValueRepository, modifier: Modifier = Modifier) {
    var answer by remember(itemId) { mutableStateOf<MarketValueAnswer?>(null) }
    var busy by remember(itemId) { mutableStateOf(false) }
    var problem by remember(itemId) { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(itemId, repository) {
        answer = (repository.load(itemId) as? MarketValueResult.Shown)?.answer
    }

    val shown = answer ?: return              // loading, or this account does not see PriceCharting values
    val colors = Slab.colors
    val match = shown.match
    val value = shown.value
    val mono = MaterialTheme.typography.bodyMedium.copy(fontFamily = FontFamily.Monospace, fontWeight = FontWeight.W500)

    Column(
        modifier = modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp)
            .clip(RoundedCornerShape(12.dp))
            .background(colors.surface)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Market value", style = MaterialTheme.typography.titleMedium, modifier = Modifier.semantics { heading() })
            Text("PriceCharting", style = MaterialTheme.typography.bodySmall, color = colors.textMuted)
        }

        if (!match.matched) {
            Text(MarketValueText.PICK_ON_THE_WEB, style = MaterialTheme.typography.bodyMedium, color = colors.textSecondary)
            return@Column
        }

        if (value != null) {
            MarketValueText.lines(value).forEach { (label, amount) ->
                val average = label.endsWith("your value", ignoreCase = true)
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(
                        label,
                        style = MaterialTheme.typography.bodyMedium.copy(fontWeight = if (average) FontWeight.SemiBold else null),
                        color = if (average) colors.textPrimary else colors.textMuted,
                    )
                    Text(amount, style = mono.copy(fontWeight = if (average) FontWeight.SemiBold else FontWeight.W500))
                }
            }
            MarketValueText.notes(value).forEach { note ->
                Text(note, style = MaterialTheme.typography.bodySmall, color = colors.textSecondary)
            }
            MarketValueChartView(MarketValueText.chart(shown.points))
        } else {
            MarketValueText.noValue(shown)?.let { Text(it, style = MaterialTheme.typography.bodyMedium, color = colors.textSecondary) }
        }

        MarketValueText.matchedLine(shown)?.let {
            Text(it, style = MaterialTheme.typography.bodySmall, color = colors.textSecondary)
        }

        TextButton(
            enabled = !busy,
            onClick = {
                busy = true
                problem = null
                scope.launch {
                    when (val next = repository.refresh(itemId)) {
                        is MarketValueResult.Shown -> answer = next.answer
                        is MarketValueResult.Failed -> problem = next.message
                        MarketValueResult.Hidden -> Unit
                    }
                    busy = false
                }
            },
        ) {
            Text("Get today's prices", color = if (busy) colors.textDisabled else colors.accent)
        }
        problem?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodyMedium,
                color = colors.danger,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
    }
}

/**
 * The comic's value over time (the web's MarketValueChart). The line is drawn in a text colour, not teal: teal is
 * reserved for what can be tapped, and the grade band colours never colour a chart.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun MarketValueChartView(chart: MarketChart?) {
    val colors = Slab.colors
    when (chart) {
        null -> Unit
        is MarketChart.FirstDay -> Text(chart.note, style = MaterialTheme.typography.bodySmall, color = colors.textSecondary)
        is MarketChart.Line -> Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            val lineColor = colors.textSecondary
            val pointFill = colors.surface
            Canvas(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(120.dp)
                    .semantics { contentDescription = chart.description },
            ) {
                val pad = 8.dp.toPx()
                val values = chart.values
                val high = values.max()
                val low = values.min()
                val span = (high - low).takeIf { it > 0 } ?: 1.0
                fun x(i: Int) = pad + i * (size.width - 2 * pad) / (values.size - 1)
                fun y(v: Double) = if (high == low) size.height / 2 else (pad + (high - v) * (size.height - 2 * pad) / span).toFloat()
                val path = Path()
                values.forEachIndexed { i, v -> if (i == 0) path.moveTo(x(i), y(v)) else path.lineTo(x(i), y(v)) }
                drawPath(path, lineColor, style = Stroke(width = 2.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round))
                values.forEachIndexed { i, v ->
                    drawCircle(pointFill, radius = 2.5.dp.toPx(), center = Offset(x(i), y(v)))
                    drawCircle(lineColor, radius = 2.5.dp.toPx(), center = Offset(x(i), y(v)), style = Stroke(width = 1.5.dp.toPx()))
                }
            }
            val caption = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(chart.change, style = caption.copy(fontWeight = FontWeight.SemiBold), color = colors.textSecondary)
                Text(chart.high, style = caption, color = colors.textMuted)
                Text(chart.low, style = caption, color = colors.textMuted)
            }
        }
    }
}
