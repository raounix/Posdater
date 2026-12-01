package app.posdater.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.time.DayOfWeek
import java.time.LocalDate
import java.time.format.TextStyle
import java.util.Locale

@Composable
fun StatsScreen(st: UiState, vm: MainViewModel) {
    val heat = st.heat
    val week = heat.takeLast(7).sumOf { it.second }
    val month = heat.takeLast(30).sumOf { it.second }
    LazyColumn(contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                StatTile("🔥", "${st.streak}", "day streak", Modifier.weight(1f))
                StatTile("📖", "$week", "read this week", Modifier.weight(1f))
                StatTile("⭐", "${st.stats?.starred ?: 0}", "saved", Modifier.weight(1f))
            }
        }
        item {
            StatCard("Reading · last 12 weeks", "$month read in the last 30 days") { Heatmap(heat) }
        }
        if (st.topicStats.isNotEmpty()) item {
            StatCard("Topics · last 30 days", "read / still unread") {
                val max = maxOf(1, st.topicStats.maxOf { it.read + it.unread })
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    st.topicStats.forEach { t ->
                        val c = colorFor(t.topic)
                        Column {
                            Row {
                                Text(t.topic?.let { "#$it" } ?: "No topic", fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                                Text("${t.read} / ${t.unread}", style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            Spacer(Modifier.height(4.dp))
                            Row(Modifier.fillMaxWidth().height(10.dp).clip(RoundedCornerShape(5.dp))
                                .background(MaterialTheme.colorScheme.surfaceVariant)) {
                                val readFrac = t.read.toFloat() / max
                                val unreadFrac = t.unread.toFloat() / max
                                if (readFrac > 0) Box(Modifier.weight(readFrac).height(10.dp).background(c))
                                if (unreadFrac > 0) Box(Modifier.weight(unreadFrac).height(10.dp).background(c.copy(alpha = 0.3f)))
                                val rest = 1f - readFrac - unreadFrac
                                if (rest > 0.001f) Spacer(Modifier.weight(rest))
                            }
                        }
                    }
                }
            }
        }
        item {
            StatCard("Library", null) {
                st.stats?.let {
                    Text("${it.sources} sources · ${it.posts} posts · ${it.unread} unread · ${it.hidden} removed",
                        style = MaterialTheme.typography.bodyMedium)
                }
                Spacer(Modifier.height(6.dp))
                Text(
                    if (st.desktop.paired) "Desktop sync: " + (st.desktop.lastSync?.let { "last ${relativeTime(it)}" } ?: "not yet")
                    else "Not synced with a desktop · ⋮ → Settings",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
private fun StatTile(emoji: String, value: String, label: String, modifier: Modifier) {
    Card(modifier, shape = RoundedCornerShape(18.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer)) {
        Column(Modifier.padding(14.dp).fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
            Text(emoji, fontSize = 22.sp)
            Text(value, style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold,
                color = MaterialTheme.colorScheme.onPrimaryContainer)
            Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onPrimaryContainer)
        }
    }
}

@Composable
private fun StatCard(title: String, subtitle: String?, content: @Composable () -> Unit) {
    Card(shape = RoundedCornerShape(18.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        elevation = CardDefaults.cardElevation(1.dp), modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp)) {
            Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            subtitle?.let { Text(it, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant) }
            Spacer(Modifier.height(12.dp))
            content()
        }
    }
}

/** GitHub-style grid: one column per week, rows Saturday..Friday. */
@Composable
private fun Heatmap(days: List<Pair<LocalDate, Int>>) {
    if (days.isEmpty()) return
    val counts = days.toMap()
    val max = maxOf(1, days.maxOf { it.second })
    val today = LocalDate.now()
    // Align columns on Saturday, the first day of the week here.
    val firstDay = days.first().first.let { d -> d.minusDays(((d.dayOfWeek.value - DayOfWeek.SATURDAY.value + 7) % 7).toLong()) }
    val weeks = ((today.toEpochDay() - firstDay.toEpochDay()) / 7 + 1).toInt()
    val base = MaterialTheme.colorScheme.primary
    val empty = MaterialTheme.colorScheme.surfaceVariant
    Row {
        Column(verticalArrangement = Arrangement.spacedBy(3.dp), modifier = Modifier.padding(end = 6.dp)) {
            (0 until 7).forEach { r ->
                val dow = firstDay.plusDays(r.toLong()).dayOfWeek
                Box(Modifier.height(16.dp), contentAlignment = Alignment.Center) {
                    Text(if (r % 2 == 0) dow.getDisplayName(TextStyle.SHORT, Locale.ENGLISH).take(2) else "",
                        style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, fontSize = 9.sp)
                }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(3.dp), modifier = Modifier.weight(1f)) {
            (0 until weeks).forEach { w ->
                Column(verticalArrangement = Arrangement.spacedBy(3.dp), modifier = Modifier.weight(1f)) {
                    (0 until 7).forEach { r ->
                        val day = firstDay.plusDays((w * 7 + r).toLong())
                        val n = counts[day]
                        val color = when {
                            day.isAfter(today) -> Color.Transparent
                            n == null || n == 0 -> empty
                            else -> base.copy(alpha = 0.25f + 0.75f * n / max)
                        }
                        Box(Modifier.fillMaxWidth().height(16.dp).clip(RoundedCornerShape(3.dp)).background(color))
                    }
                }
            }
        }
    }
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
        Text("Less", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        listOf(0f, 0.3f, 0.55f, 0.8f, 1f).forEach { a ->
            Spacer(Modifier.width(3.dp))
            Box(Modifier.size(11.dp).clip(RoundedCornerShape(2.dp)).background(if (a == 0f) empty else base.copy(alpha = a)))
        }
        Spacer(Modifier.width(4.dp))
        Text("More", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}
