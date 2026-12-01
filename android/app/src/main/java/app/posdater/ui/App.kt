package app.posdater.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Email
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.posdater.data.Note
import app.posdater.data.PlanStatus
import app.posdater.data.PostRow
import coil.compose.AsyncImage
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

@Composable
fun App(vm: MainViewModel, onExport: () -> Unit, onImport: (Boolean) -> Unit) {
    val st by vm.state.collectAsStateWithLifecycle()
    val snackbar = remember { SnackbarHostState() }
    LaunchedEffect(Unit) {
        vm.messages.collect { m ->
            val result = snackbar.showSnackbar(
                m.text, actionLabel = m.actionLabel,
                duration = if (m.action != null) SnackbarDuration.Long else SnackbarDuration.Short,
            )
            if (result == SnackbarResult.ActionPerformed) m.action?.invoke()
        }
    }
    val reader = st.reader
    when {
        reader != null -> {
            BackHandler { vm.closeReader() }
            ReaderScreen(reader, vm, snackbar)
        }
        st.screen != Screen.MAIN -> {
            BackHandler { vm.openScreen(Screen.MAIN) }
            ManageScreen(st, vm, snackbar, onExport, onImport)
        }
        else -> MainScreen(st, vm, snackbar)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun MainScreen(st: UiState, vm: MainViewModel, snackbar: SnackbarHostState) {
    var menu by remember { mutableStateOf(false) }
    Scaffold(
        snackbarHost = { SnackbarHost(snackbar) },
        topBar = {
            Column {
                TopAppBar(
                    title = {
                        if (st.searchOpen) {
                            TextField(
                                value = st.query, onValueChange = vm::setQuery,
                                placeholder = { Text("Search titles, authors, excerpts") },
                                singleLine = true, modifier = Modifier.fillMaxWidth(),
                                colors = TextFieldDefaults.colors(
                                    focusedContainerColor = Color.Transparent, unfocusedContainerColor = Color.Transparent),
                            )
                        } else {
                            Column {
                                Text("Posdater", fontWeight = FontWeight.Bold)
                                st.stats?.let { Text("${it.unread} unread", style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant) }
                            }
                        }
                    },
                    navigationIcon = {
                        if (st.searchOpen) IconButton(onClick = { vm.setSearchOpen(false) }) {
                            Icon(Icons.AutoMirrored.Filled.ArrowBack, "Close search")
                        }
                    },
                    actions = {
                        if (!st.searchOpen) {
                            IconButton(onClick = { vm.setSearchOpen(true) }) { Icon(Icons.Filled.Search, "Search") }
                            IconButton(onClick = vm::surprise) { Text("🎲", fontSize = 20.sp) }
                            IconButton(onClick = vm::sync, enabled = st.sync == null) { Icon(Icons.Filled.Refresh, "Check feeds") }
                        }
                        Box {
                            IconButton(onClick = { menu = true }) { Icon(Icons.Filled.MoreVert, "More") }
                            DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                                DropdownMenuItem(text = { Text("Sources") }, onClick = { menu = false; vm.openScreen(Screen.SOURCES) })
                                DropdownMenuItem(text = { Text("Daily plan") }, onClick = { menu = false; vm.openScreen(Screen.PLAN) })
                                DropdownMenuItem(text = { Text("Filters") }, onClick = { menu = false; vm.openScreen(Screen.FILTERS) })
                                DropdownMenuItem(text = { Text("Settings") }, onClick = { menu = false; vm.openScreen(Screen.SETTINGS) })
                                DropdownMenuItem(text = { Text("Mark all read") }, onClick = { menu = false; vm.markAllRead() })
                            }
                        }
                    },
                )
                st.sync?.let { p ->
                    LinearProgressIndicator(
                        progress = { if (p.total > 0) p.done.toFloat() / p.total else 0f },
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Text(
                        "${p.done}/${p.total} · ${p.current}" + if (p.new > 0) " · +${p.new} new" else "",
                        style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
                    )
                }
            }
        },
        bottomBar = {
            NavigationBar {
                Tab.entries.forEach { tab ->
                    NavigationBarItem(
                        selected = st.tab == tab && st.sourceFilter == null,
                        onClick = { vm.setSourceFilter(null); vm.selectTab(tab) },
                        label = { Text(tab.label) },
                        icon = {
                            val count = when (tab) {
                                Tab.UNREAD -> st.stats?.unread
                                Tab.SAVED -> st.stats?.starred
                                Tab.TODAY -> st.plan?.let { it.total - it.done }
                                else -> null
                            }
                            BadgedBox(badge = { if (count != null && count > 0) Badge { Text(if (count > 99) "99+" else "$count") } }) {
                                Icon(
                                    when (tab) {
                                        Tab.TODAY -> Icons.Filled.Home
                                        Tab.UNREAD -> Icons.Filled.Email
                                        Tab.ALL -> Icons.AutoMirrored.Filled.List
                                        Tab.SAVED -> Icons.Filled.Star
                                    }, tab.label,
                                )
                            }
                        },
                    )
                }
            }
        },
    ) { padding ->
        PullToRefreshBox(
            isRefreshing = st.sync != null, onRefresh = vm::sync,
            modifier = Modifier.fillMaxSize().padding(padding),
        ) {
            PostList(st, vm)
        }
    }
}

@Composable
private fun PostList(st: UiState, vm: MainViewModel) {
    LazyColumn(
        contentPadding = PaddingValues(12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
        modifier = Modifier.fillMaxSize(),
    ) {
        st.sourceFilter?.let { id ->
            val name = st.sources.firstOrNull { it.id == id }?.display ?: "source"
            item {
                AssistChip(onClick = { vm.setSourceFilter(null) }, label = { Text("Only $name") },
                    trailingIcon = { Icon(Icons.Filled.Close, "Clear", Modifier.size(16.dp)) })
            }
        }
        val plan = st.plan
        if (st.planView && plan != null) {
            item { PlanHeader(plan, onRebuild = vm::rebuildPlan, onSettings = { vm.openScreen(Screen.PLAN) },
                showTip = st.topics.isEmpty()) }
            itemsIndexed(plan.items, key = { _, p -> p.guid }) { i, p ->
                PostCard(p, number = i + 1, vm = vm, onSwap = if (!p.read) ({ vm.swap(p) }) else null)
            }
            if (st.notes.isNotEmpty()) {
                item {
                    Text("YOUR NOTES THIS WEEK", style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 16.dp, start = 4.dp))
                }
                items(st.notes, key = { "note-${it.id}" }) { NoteCard(it) { vm.openReader(it.id) } }
            }
        } else {
            items(st.posts, key = { it.guid }) { p -> PostCard(p, number = null, vm = vm, onSwap = null) }
        }
        if (!st.loading && st.posts.isEmpty()) {
            item { EmptyState(st) }
        }
    }
}

@Composable
private fun EmptyState(st: UiState) {
    val text = when {
        st.query.isNotBlank() -> "No posts match “${st.query}”."
        st.stats?.sources == 0 -> "You are not following anything yet.\nOpen ⋮ → Sources to follow a Medium account, tag, YouTube channel or blog, or import an OPML file in Settings."
        st.tab == Tab.TODAY -> "Nothing unread to plan from. Pull down to check feeds."
        st.tab == Tab.SAVED -> "Nothing saved. Tap ☆ on a post to keep it here."
        else -> "All caught up. Pull down to check feeds."
    }
    Text(text, textAlign = androidx.compose.ui.text.style.TextAlign.Center,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.fillMaxWidth().padding(vertical = 48.dp, horizontal = 24.dp))
}

@Composable
fun PlanHeader(plan: PlanStatus, onRebuild: () -> Unit, onSettings: () -> Unit, showTip: Boolean) {
    Card(
        colors = CardDefaults.cardColors(
            containerColor = if (plan.complete) OkColor.copy(alpha = 0.12f) else MaterialTheme.colorScheme.primaryContainer),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(
                        plan.weekday + (plan.topic?.let { " · " + it.replaceFirstChar(Char::uppercase) } ?: ""),
                        style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold,
                    )
                    Text(
                        when {
                            plan.total == 0 -> "No plan today — nothing unread to pick from."
                            plan.complete -> "🎉 Done for today. Anything more is a bonus."
                            else -> "${plan.done} of ${plan.total} read · about ${plan.minutesLeft} min left"
                        },
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
                if (plan.streak > 0) Text("🔥 ${plan.streak}", fontWeight = FontWeight.Bold, color = StarColor, fontSize = 18.sp)
            }
            if (plan.total > 0) {
                Spacer(Modifier.height(10.dp))
                LinearProgressIndicator(
                    progress = { plan.done.toFloat() / plan.total },
                    color = OkColor, modifier = Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(3.dp)),
                )
            }
            Row(Modifier.padding(top = 6.dp)) {
                TextButton(onClick = onRebuild) { Text("↻ Pick again") }
                TextButton(onClick = onSettings) { Text("⚙ Plan") }
            }
            if (showTip) {
                Text("Tip: give your sources topics (⋮ → Sources) and pick a topic per weekday (⋮ → Daily plan) to read one subject a day.",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

@Composable
fun PostCard(p: PostRow, number: Int?, vm: MainViewModel, onSwap: (() -> Unit)?) {
    Card(
        onClick = { vm.openReader(p.id) },
        modifier = Modifier.fillMaxWidth().alpha(if (p.read && number == null) 0.55f else 1f),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp),
    ) {
        Row(Modifier.padding(start = 14.dp, end = 14.dp, top = 12.dp), verticalAlignment = Alignment.Top) {
            if (number != null) {
                Box(
                    Modifier.size(26.dp).clip(CircleShape)
                        .background(if (p.read) OkColor.copy(alpha = 0.18f) else MaterialTheme.colorScheme.primaryContainer),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(if (p.read) "✓" else "$number", fontWeight = FontWeight.Bold, fontSize = 13.sp,
                        color = if (p.read) OkColor else MaterialTheme.colorScheme.primary)
                }
                Spacer(Modifier.width(10.dp))
            }
            Column(Modifier.weight(1f)) {
                Text(p.title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold,
                    maxLines = 3, overflow = TextOverflow.Ellipsis,
                    color = if (p.read && number != null) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface)
                p.summary?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 3.dp))
                }
                Text(
                    listOfNotNull(p.author, relativeTime(p.published), p.minutes?.let { "$it min" }, p.sourceName.ifEmpty { null })
                        .joinToString(" · "),
                    style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 5.dp),
                )
            }
            p.image?.let {
                Spacer(Modifier.width(10.dp))
                AsyncImage(model = thumbUrl(it), contentDescription = null, contentScale = ContentScale.Crop,
                    modifier = Modifier.size(64.dp).clip(RoundedCornerShape(8.dp)))
            }
        }
        Row(Modifier.fillMaxWidth().padding(end = 4.dp), horizontalArrangement = Arrangement.End) {
            if (onSwap != null) TextButton(onClick = onSwap) { Text("⇄ Swap") }
            TextButton(onClick = { vm.toggleStar(p) }) {
                Text(if (p.starred) "★" else "☆", color = if (p.starred) StarColor else MaterialTheme.colorScheme.onSurfaceVariant, fontSize = 18.sp)
            }
            TextButton(onClick = { vm.setRead(p, !p.read) }) {
                Text(if (p.read) "Unread" else "✓ Read", color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            TextButton(onClick = { vm.hide(p) }) { Text("✕", color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
    }
}

@Composable
private fun NoteCard(n: Note, onClick: () -> Unit) {
    OutlinedButton(onClick = onClick, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth(),
        contentPadding = PaddingValues(12.dp)) {
        Column(Modifier.fillMaxWidth()) {
            Text(n.title, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(n.note, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface)
        }
    }
}

/** Medium's CDN serves any width; a 64dp thumbnail does not need the 2600px original. */
fun thumbUrl(src: String): String =
    if ("medium.com" in src && Regex("/max/\\d+/").containsMatchIn(src)) src.replace(Regex("/max/\\d+/"), "/max/320/") else src

fun relativeTime(iso: String?): String? {
    val then = runCatching { Instant.parse(iso) }.getOrNull() ?: return null
    val d = Duration.between(then, Instant.now())
    return when {
        d.isNegative -> "just now"
        d.toMinutes() < 60 -> "${d.toMinutes()}m ago"
        d.toHours() < 24 -> "${d.toHours()}h ago"
        d.toDays() < 30 -> "${d.toDays()}d ago"
        else -> DateTimeFormatter.ofPattern("d MMM yyyy").format(then.atZone(ZoneId.systemDefault()))
    }
}
