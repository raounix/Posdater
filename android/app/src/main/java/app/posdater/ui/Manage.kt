package app.posdater.ui

import android.app.TimePickerDialog
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.background
import app.posdater.data.AppSettings
import app.posdater.data.Kinds
import app.posdater.data.PlanSettings
import app.posdater.data.Planner
import app.posdater.data.SourceRow
import app.posdater.data.inferKind
import java.time.LocalDate
import java.time.LocalTime
import java.time.format.TextStyle
import java.util.Locale

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ManageScreen(st: UiState, vm: MainViewModel, snackbar: SnackbarHostState, onExport: () -> Unit, onImport: (Boolean) -> Unit) {
    val title = when (st.screen) {
        Screen.SOURCES -> "Sources"
        Screen.FILTERS -> "Filters"
        Screen.PLAN -> "Daily plan"
        else -> "Settings"
    }
    Scaffold(
        snackbarHost = { SnackbarHost(snackbar) },
        topBar = {
            TopAppBar(
                title = { Text(title) },
                navigationIcon = { IconButton(onClick = { vm.openScreen(Screen.MAIN) }) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") } },
            )
        },
    ) { padding ->
        Box(Modifier.fillMaxSize().padding(padding)) {
            when (st.screen) {
                Screen.SOURCES -> SourcesScreen(st, vm)
                Screen.FILTERS -> FiltersScreen(st, vm)
                Screen.PLAN -> PlanScreen(st, vm)
                else -> SettingsScreen(st, vm, onExport, onImport)
            }
        }
    }
}

// ---------------------------------------------------------------- helpers

@Composable
fun <T> Picker(label: String, options: List<Pair<T, String>>, selected: T, onSelect: (T) -> Unit, modifier: Modifier = Modifier) {
    var open by remember { mutableStateOf(false) }
    Box(modifier) {
        OutlinedButton(onClick = { open = true }, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(8.dp)) {
            Text((if (label.isNotEmpty()) "$label: " else "") + (options.firstOrNull { it.first == selected }?.second ?: "—"),
                maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            Text(" ▾")
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            options.forEach { (value, text) ->
                DropdownMenuItem(text = { Text(text) }, onClick = { onSelect(value); open = false })
            }
        }
    }
}

@Composable
private fun SectionTitle(text: String) {
    Text(text.uppercase(), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.padding(top = 18.dp, bottom = 6.dp, start = 4.dp))
}

@Composable
private fun Stepper(label: String, value: Int, range: IntRange, suffix: String = "", onChange: (Int) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
        Text(label, modifier = Modifier.weight(1f))
        TextButton(onClick = { onChange((value - 1).coerceIn(range)) }) { Text("−") }
        Text("$value$suffix", fontWeight = FontWeight.Bold)
        TextButton(onClick = { onChange((value + 1).coerceIn(range)) }) { Text("+") }
    }
}

// ---------------------------------------------------------------- sources

@Composable
private fun SourcesScreen(st: UiState, vm: MainViewModel) {
    var kind by remember { mutableStateOf(st.followPrefill?.let { inferKind(it) } ?: Kinds.MEDIUM_USER) }
    var value by remember { mutableStateOf(st.followPrefill ?: "") }
    var backfill by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var selected by remember { mutableStateOf<SourceRow?>(null) }

    LazyColumn(contentPadding = PaddingValues(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant)) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Follow something", fontWeight = FontWeight.Bold)
                    Picker("", Kinds.LABELS.map { it.key to it.value }, kind, { kind = it })
                    OutlinedTextField(
                        value = value,
                        onValueChange = { value = it; inferKind(it)?.let { k -> kind = k } },
                        placeholder = { Text(Kinds.HINTS[kind] ?: "") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                    )
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = backfill, onCheckedChange = { backfill = it })
                        Text("Keep its existing posts unread", style = MaterialTheme.typography.bodySmall)
                    }
                    Button(
                        onClick = {
                            busy = true
                            vm.follow(kind, value, backfill) { ok -> busy = false; if (ok) value = "" }
                        },
                        enabled = !busy && value.isNotBlank(), modifier = Modifier.fillMaxWidth(),
                    ) {
                        if (busy) CircularProgressIndicator(Modifier.height(18.dp).width(18.dp), strokeWidth = 2.dp)
                        else Text("Follow")
                    }
                }
            }
        }
        val groups = st.sources.groupBy { it.kind }
        for ((k, rows) in groups) {
            item(key = "h-$k") { SectionTitle("${Kinds.LABELS[k] ?: k} · ${rows.size}") }
            items(rows, key = { "s-${it.id}" }) { s ->
                Card(onClick = { selected = s }, modifier = Modifier.fillMaxWidth(),
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                    Row(Modifier.padding(horizontal = 14.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(s.display, fontWeight = FontWeight.Medium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            val sub = listOfNotNull(
                                s.topic?.let { "#$it" },
                                if (s.failures >= 3) "⚠ failing ×${s.failures}" else null,
                            ).joinToString("  ")
                            if (sub.isNotEmpty()) Text(sub, style = MaterialTheme.typography.labelSmall,
                                color = if (s.failures >= 3) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary)
                        }
                        Text("${s.unread}/${s.total}", style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
        if (st.sources.isEmpty()) item {
            Text("Not following anything yet. Add a source above, or import an OPML file from Settings.",
                color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 16.dp))
        }
    }
    selected?.let { s -> SourceDialog(s, st.topics, vm) { selected = null } }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SourceDialog(s: SourceRow, topics: List<String>, vm: MainViewModel, dismiss: () -> Unit) {
    var topic by remember { mutableStateOf(s.topic ?: "") }
    var confirmUnfollow by remember { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = dismiss,
        title = { Text(s.display, maxLines = 2, overflow = TextOverflow.Ellipsis) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("${Kinds.LABELS[s.kind]} · ${s.unread} unread of ${s.total}", style = MaterialTheme.typography.bodySmall)
                s.lastError?.let { Text("Last error: $it", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error) }
                OutlinedTextField(value = topic, onValueChange = { topic = it.take(40) }, singleLine = true,
                    label = { Text("Topic (for the daily plan)") }, placeholder = { Text("e.g. security") })
                if (topics.isNotEmpty()) FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    topics.forEach { t -> FilterChip(selected = topic.trim().lowercase() == t, onClick = { topic = t }, label = { Text(t) }) }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    OutlinedButton(onClick = { vm.setSourceFilter(s.id); dismiss() }) { Text("Show posts") }
                    OutlinedButton(onClick = { vm.syncSource(s.id) }) { Text("↻ Check") }
                }
                TextButton(onClick = {
                    if (confirmUnfollow) { vm.unfollow(s); dismiss() } else confirmUnfollow = true
                }) {
                    Text(if (confirmUnfollow) "Tap again to unfollow" else "Unfollow", color = MaterialTheme.colorScheme.error)
                }
            }
        },
        confirmButton = {
            TextButton(onClick = { if (topic.trim() != (s.topic ?: "")) vm.setTopic(s, topic); dismiss() }) { Text("Done") }
        },
    )
}

// ---------------------------------------------------------------- filters

@Composable
private fun FiltersScreen(st: UiState, vm: MainViewModel) {
    var action by remember { mutableStateOf("mute") }
    var pattern by remember { mutableStateOf("") }
    var sourceId by remember { mutableStateOf<Long?>(null) }
    val sourceOptions = listOf<Pair<Long?, String>>(null to "Everywhere") + st.sources.map { it.id to it.display }

    LazyColumn(contentPadding = PaddingValues(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant)) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        FilterChip(selected = action == "mute", onClick = { action = "mute" }, label = { Text("Mute") })
                        FilterChip(selected = action == "require", onClick = {
                            action = "require"; if (sourceId == null) sourceId = st.sources.firstOrNull()?.id
                        }, label = { Text("Only show posts with") })
                    }
                    OutlinedTextField(value = pattern, onValueChange = { pattern = it.take(200) }, singleLine = true,
                        placeholder = { Text("word or phrase") }, modifier = Modifier.fillMaxWidth())
                    Picker("In", if (action == "require") sourceOptions.drop(1) else sourceOptions, sourceId, { sourceId = it })
                    Button(onClick = { vm.addRule(action, pattern, sourceId); pattern = "" },
                        enabled = pattern.isNotBlank() && (action == "mute" || sourceId != null), modifier = Modifier.fillMaxWidth()) {
                        Text("Add filter")
                    }
                    Text("Mute drops posts that mention it. “Only show posts with” keeps just the posts of one source that mention it — " +
                        "good for taming a busy tag. Whole words, title + author + excerpt. Adding a filter also clears matching unread posts.",
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        items(st.rules, key = { it.id }) { r ->
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), modifier = Modifier.fillMaxWidth()) {
                Row(Modifier.padding(start = 14.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(if (r.action == "mute") "MUTE" else "ONLY", style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.Bold,
                        color = if (r.action == "mute") MaterialTheme.colorScheme.error else OkColor)
                    Spacer(Modifier.width(10.dp))
                    Column(Modifier.weight(1f)) {
                        Text("“${r.pattern}”", fontWeight = FontWeight.Medium)
                        Text(r.sourceValue?.let { "in $it" } ?: "everywhere", style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    IconButton(onClick = { vm.removeRule(r) }) { Icon(Icons.Filled.Delete, "Remove") }
                }
            }
        }
        if (st.rules.isEmpty()) item {
            Text("No filters yet.", color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 12.dp))
        }
    }
}

// ------------------------------------------------------------- daily plan

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun PlanScreen(st: UiState, vm: MainViewModel) {
    var s by remember { mutableStateOf(st.planSettings) }
    val context = LocalContext.current
    val today = LocalDate.now().dayOfWeek
    fun pickTime(current: String, set: (String) -> Unit) {
        val t = runCatching { LocalTime.parse(current) }.getOrDefault(LocalTime.of(9, 0))
        TimePickerDialog(context, { _, h, m -> set("%02d:%02d".format(h, m)) }, t.hour, t.minute, true).show()
    }

    LazyColumn(contentPadding = PaddingValues(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        item {
            Text("Each day gets a few posts picked in advance — saved ones first, then ones that fit a short break, " +
                "then the newest, one per source. Finishing them is the day's goal.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            SectionTitle("Size")
            Stepper("Posts per day", s.size, 1..10) { s = s.copy(size = it) }
            Stepper("Prefer posts up to", s.maxMinutes, 3..120, " min") { s = s.copy(maxMinutes = it) }
            Stepper("Let unread go after", s.expireDays, 0..365, if (s.expireDays == 0) " (never)" else " days") { s = s.copy(expireDays = it) }
            Text("Saved posts and today's plan are never let go.", style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)

            SectionTitle("Topic of the day")
            if (st.topics.isEmpty()) Text("No topics yet. Open ⋮ → Sources, tap a source and give it a topic (e.g. security, javascript).",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        items(Planner.WEEK_FROM_SATURDAY, key = { it.name }) { day ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(day.getDisplayName(TextStyle.FULL, Locale.ENGLISH) + if (day == today) " · today" else "",
                    fontWeight = if (day == today) FontWeight.Bold else FontWeight.Normal,
                    color = if (day == today) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface,
                    modifier = Modifier.weight(1f))
                val options = listOf<Pair<String?, String>>(null to "Anything") + st.topics.map { it to it }
                Picker("", options, s.schedule[day.value], { t ->
                    s = s.copy(schedule = if (t == null) s.schedule - day.value else s.schedule + (day.value to t))
                }, Modifier.weight(1.2f))
            }
        }
        item {
            SectionTitle("Notifications")
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Morning plan", Modifier.weight(1f))
                OutlinedButton(onClick = { pickTime(s.morning) { s = s.copy(morning = it) } }) { Text(s.morning) }
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Reminder (only if something is left)", Modifier.weight(1f))
                OutlinedButton(onClick = { pickTime(s.reminder) { s = s.copy(reminder = it) } }) { Text(s.reminder) }
            }
            Text("On these days", style = MaterialTheme.typography.bodyMedium, modifier = Modifier.padding(top = 8.dp))
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Planner.WEEK_FROM_SATURDAY.forEach { d ->
                    FilterChip(
                        selected = d.value in s.workdays,
                        onClick = { s = s.copy(workdays = if (d.value in s.workdays) s.workdays - d.value else s.workdays + d.value) },
                        label = { Text(d.getDisplayName(TextStyle.SHORT, Locale.ENGLISH)) },
                    )
                }
            }
            Spacer(Modifier.height(16.dp))
            Button(onClick = { vm.savePlanSettings(s) }, modifier = Modifier.fillMaxWidth()) { Text("Save plan settings") }
        }
    }
}

// --------------------------------------------------------------- settings

@Composable
private fun SettingsScreen(st: UiState, vm: MainViewModel, onExport: () -> Unit, onImport: (Boolean) -> Unit) {
    val a = st.appSettings
    var importBackfill by remember { mutableStateOf(false) }
    LazyColumn(contentPadding = PaddingValues(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        item { DesktopSyncCard(st, vm) }
        item {
            SectionTitle("Appearance")
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("system" to "System", "light" to "Light", "dark" to "Dark").forEach { (k, label) ->
                    FilterChip(selected = a.theme == k, onClick = { vm.saveAppSettings(a.copy(theme = k)) }, label = { Text(label) })
                }
            }

            SectionTitle("Background checks")
            Text("Check feeds every", style = MaterialTheme.typography.bodyMedium)
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf(1, 3, 6, 12).forEach { h ->
                    FilterChip(selected = a.syncHours == h, onClick = { vm.saveAppSettings(a.copy(syncHours = h)) }, label = { Text("${h}h") })
                }
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Notify about new posts", Modifier.weight(1f))
                Switch(checked = a.notifyNew, onCheckedChange = { vm.saveAppSettings(a.copy(notifyNew = it)) })
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Daily plan notifications", Modifier.weight(1f))
                Switch(checked = a.notifyPlan, onCheckedChange = { vm.saveAppSettings(a.copy(notifyPlan = it)) })
            }

            SectionTitle("Import / export (OPML)")
            Text("Move your subscriptions in from Posdater on your computer (main.py opml export) or any feed reader.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(checked = importBackfill, onCheckedChange = { importBackfill = it })
                Text("Keep imported feeds' existing posts unread", style = MaterialTheme.typography.bodySmall)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = { onImport(importBackfill) }) { Text("Import OPML") }
                OutlinedButton(onClick = onExport) { Text("Export OPML") }
            }

            SectionTitle("Reading · last 14 days")
            ActivityBars(st.activity)
            st.stats?.let {
                Text("${it.sources} sources · ${it.posts} posts · ${it.unread} unread · ${it.starred} saved",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(top = 8.dp))
            }
            HorizontalDivider(Modifier.padding(vertical = 16.dp))
            Text("Posdater for Android · everything runs and is stored on this phone.",
                style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
private fun ActivityBars(days: List<Pair<LocalDate, Int>>) {
    val max = maxOf(1, days.maxOfOrNull { it.second } ?: 1)
    val week = days.takeLast(7).sumOf { it.second }
    Text("$week read this week", style = MaterialTheme.typography.bodyMedium)
    Row(Modifier.fillMaxWidth().height(56.dp).padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(3.dp),
        verticalAlignment = Alignment.Bottom) {
        days.forEach { (_, n) ->
            Box(Modifier.weight(1f).fillMaxHeight(maxOf(0.06f, n.toFloat() / max)).clip(RoundedCornerShape(topStart = 2.dp, topEnd = 2.dp))
                .background(if (n > 0) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outlineVariant))
        }
    }
}


// ----------------------------------------------------------- desktop sync

@Composable
private fun DesktopSyncCard(st: UiState, vm: MainViewModel) {
    val d = st.desktop
    var address by remember(d.address) { mutableStateOf(d.address) }
    var code by remember { mutableStateOf("") }
    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer),
        shape = RoundedCornerShape(18.dp), modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("🔄 Sync with desktop", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            Text(
                if (d.paired) "Sources, topics, read and saved posts, notes, filters and the daily plan stay the same " +
                    "on this phone and Posdater on your computer whenever both are on the same network."
                else "On the computer run  python3 main.py sync-info  (or open the web app → Manage → Phone sync) " +
                    "and enter the address and code it shows.",
                style = MaterialTheme.typography.bodySmall,
            )
            if (d.paired) {
                Text("Desktop: ${d.address}", fontWeight = FontWeight.Medium)
                Text(
                    d.lastSync?.let { "Last sync ${relativeTime(it)}" } ?: "Not synced yet",
                    style = MaterialTheme.typography.labelMedium,
                )
                d.lastError?.let {
                    Text("Last attempt: $it", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.error)
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = { vm.syncDesktopNow() }, enabled = !d.busy) {
                        if (d.busy) CircularProgressIndicator(Modifier.height(18.dp).width(18.dp), strokeWidth = 2.dp)
                        else Text("Sync now")
                    }
                    OutlinedButton(onClick = vm::forgetDesktop, enabled = !d.busy) { Text("Unpair") }
                }
            } else {
                OutlinedTextField(value = address, onValueChange = { address = it.trim() }, singleLine = true,
                    label = { Text("Address") }, placeholder = { Text("192.168.1.10:8000") }, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(value = code, onValueChange = { code = it.uppercase().take(24) }, singleLine = true,
                    label = { Text("Pairing code") }, placeholder = { Text("ABCD-EFGH-IJKL-MNOP") }, modifier = Modifier.fillMaxWidth())
                Button(onClick = { vm.pairDesktop(address, code) }, enabled = !d.busy && address.isNotBlank() && code.length >= 8,
                    modifier = Modifier.fillMaxWidth()) {
                    if (d.busy) CircularProgressIndicator(Modifier.height(18.dp).width(18.dp), strokeWidth = 2.dp)
                    else Text("Connect and sync")
                }
            }
        }
    }
}
