package app.posdater.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.animateColorAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.DateRange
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
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.material3.Switch
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.posdater.data.Kinds
import app.posdater.data.Length
import app.posdater.data.Note
import app.posdater.data.Period
import app.posdater.data.PlanStatus
import app.posdater.data.PostFilter
import app.posdater.data.PostRow
import app.posdater.data.Sort
import coil.compose.AsyncImage
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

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

// ------------------------------------------------------------- colours

private val TOPIC_PALETTE = listOf(
    Color(0xFF2563EB), Color(0xFF7C3AED), Color(0xFFDB2777), Color(0xFFEA580C),
    Color(0xFF16A34A), Color(0xFF0891B2), Color(0xFFCA8A04), Color(0xFF4F46E5),
)

/** A stable colour per topic or source name, so they are recognisable at a glance. */
fun colorFor(key: String?): Color =
    if (key.isNullOrEmpty()) Color(0xFF64748B) else TOPIC_PALETTE[Math.floorMod(key.hashCode(), TOPIC_PALETTE.size)]

private fun greeting(): String = when (LocalTime.now().hour) {
    in 5..11 -> "Good morning"
    in 12..16 -> "Good afternoon"
    in 17..21 -> "Good evening"
    else -> "Good night"
}

// ---------------------------------------------------------- main screen

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun MainScreen(st: UiState, vm: MainViewModel, snackbar: SnackbarHostState) {
    var menu by remember { mutableStateOf(false) }
    var sheet by remember { mutableStateOf(false) }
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
                                Text(greeting(), style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                                Text(
                                    LocalDate.now().format(DateTimeFormatter.ofPattern("EEEE, d MMMM", Locale.ENGLISH)) +
                                        (st.stats?.let { " · ${it.unread} unread" } ?: ""),
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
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
                                DropdownMenuItem(text = { Text("Filters (mute / only)") }, onClick = { menu = false; vm.openScreen(Screen.FILTERS) })
                                DropdownMenuItem(text = { Text("Settings & desktop sync") }, onClick = { menu = false; vm.openScreen(Screen.SETTINGS) })
                                if (st.desktop.paired) DropdownMenuItem(text = { Text("Sync with desktop now") },
                                    onClick = { menu = false; vm.syncDesktopNow() })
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
                if (st.desktop.busy) LinearProgressIndicator(Modifier.fillMaxWidth().height(2.dp), color = MaterialTheme.colorScheme.tertiary)
                if (st.tab != Tab.STATS) FilterBar(st, vm) { sheet = true }
            }
        },
        bottomBar = { BottomBar(st, vm) },
    ) { padding ->
        if (st.tab == Tab.STATS) {
            Box(Modifier.fillMaxSize().padding(padding)) { StatsScreen(st, vm) }
        } else {
            PullToRefreshBox(
                isRefreshing = st.sync != null, onRefresh = vm::sync,
                modifier = Modifier.fillMaxSize().padding(padding),
            ) { PostList(st, vm) }
        }
    }
    if (sheet) FilterSheet(st, vm) { sheet = false }
}

@Composable
private fun BottomBar(st: UiState, vm: MainViewModel) {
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
                                Tab.STATS -> Icons.Filled.DateRange
                            }, tab.label,
                        )
                    }
                },
            )
        }
    }
}

// --------------------------------------------------------------- filters

@Composable
private fun FilterBar(st: UiState, vm: MainViewModel, openSheet: () -> Unit) {
    val f = st.filter
    val hasUntagged = st.sources.any { it.topic == null }
    LazyRow(
        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        item {
            val n = f.advancedCount
            FilterChip(
                selected = n > 0, onClick = openSheet,
                label = { Text(if (n > 0) "Filters · $n" else "Filters") },
                leadingIcon = { Text("⚙", fontSize = 14.sp) },
            )
        }
        if (st.topics.isNotEmpty()) {
            item {
                FilterChip(selected = f.topic == null, onClick = { vm.setFilter(f.copy(topic = null)) }, label = { Text("All topics") })
            }
            items(st.topics, key = { "t-$it" }) { t ->
                val c = colorFor(t)
                FilterChip(
                    selected = f.topic == t,
                    onClick = { vm.setFilter(f.copy(topic = if (f.topic == t) null else t)) },
                    label = { Text("#$t") },
                    leadingIcon = { Box(Modifier.size(8.dp).clip(CircleShape).background(c)) },
                    colors = FilterChipDefaults.filterChipColors(selectedContainerColor = c.copy(alpha = 0.22f)),
                )
            }
            if (hasUntagged) item {
                FilterChip(selected = f.topic == "", onClick = { vm.setFilter(f.copy(topic = if (f.topic == "") null else "")) },
                    label = { Text("No topic") })
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
private fun FilterSheet(st: UiState, vm: MainViewModel, dismiss: () -> Unit) {
    val f = st.filter
    ModalBottomSheet(onDismissRequest = dismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.padding(horizontal = 20.dp).padding(bottom = 28.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Filter posts", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                TextButton(onClick = { vm.setFilter(PostFilter(topic = f.topic)) }, enabled = f.advancedCount > 0) { Text("Reset") }
            }
            SheetLabel("Source")
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf(null to "Everything", "medium" to "Medium", Kinds.YOUTUBE to "YouTube", Kinds.RSS to "Blogs & feeds").forEach { (k, label) ->
                    FilterChip(selected = f.kind == k, onClick = { vm.setFilter(f.copy(kind = k)) }, label = { Text(label) })
                }
            }
            SheetLabel("Published")
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Period.entries.forEach { p -> FilterChip(selected = f.period == p, onClick = { vm.setFilter(f.copy(period = p)) }, label = { Text(p.label) }) }
            }
            SheetLabel("Length")
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Length.entries.forEach { l -> FilterChip(selected = f.length == l, onClick = { vm.setFilter(f.copy(length = l)) }, label = { Text(l.label) }) }
            }
            SheetLabel("Order")
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Sort.entries.forEach { s -> FilterChip(selected = f.sort == s, onClick = { vm.setFilter(f.copy(sort = s)) }, label = { Text(s.label) }) }
            }
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
                Text("Only posts with a picture", Modifier.weight(1f))
                Switch(checked = f.withImage, onCheckedChange = { vm.setFilter(f.copy(withImage = it)) })
            }
            Text("${st.posts.size} post(s) match", style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 6.dp))
        }
    }
}

@Composable
private fun SheetLabel(text: String) {
    Text(text.uppercase(), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.padding(top = 10.dp))
}

// ------------------------------------------------------------------ list

@Composable
private fun PostList(st: UiState, vm: MainViewModel) {
    LazyColumn(
        contentPadding = PaddingValues(start = 12.dp, end = 12.dp, top = 4.dp, bottom = 16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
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
            item(key = "plan-head") { PlanHeader(plan, onRebuild = vm::rebuildPlan, onSettings = { vm.openScreen(Screen.PLAN) },
                showTip = st.topics.isEmpty()) }
            itemsIndexed(plan.items, key = { _, p -> p.guid }) { i, p ->
                Box(Modifier.animateItem()) {
                    SwipeablePost(p, vm) { PostCard(p, number = i + 1, vm = vm, onSwap = if (!p.read) ({ vm.swap(p) }) else null) }
                }
            }
            if (st.notes.isNotEmpty()) {
                item(key = "notes-h") {
                    Text("YOUR NOTES THIS WEEK", style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 16.dp, start = 4.dp))
                }
                items(st.notes, key = { "note-${it.id}" }) { NoteCard(it) { vm.openReader(it.id) } }
            }
        } else {
            itemsIndexed(st.posts, key = { _, p -> p.guid }) { i, p ->
                Box(Modifier.animateItem()) {
                    SwipeablePost(p, vm) {
                        if (i == 0 && p.image != null && st.query.isBlank()) HeroCard(p, vm) else PostCard(p, number = null, vm = vm, onSwap = null)
                    }
                }
            }
        }
        if (!st.loading && st.posts.isEmpty()) item(key = "empty") { EmptyState(st) }
    }
}

/** Swipe right: read / unread. Swipe left: save. The card springs back either way. */
@Composable
private fun SwipeablePost(p: PostRow, vm: MainViewModel, content: @Composable () -> Unit) {
    var lastFired by remember { mutableLongStateOf(0L) }
    val state = rememberSwipeToDismissBoxState(confirmValueChange = { value ->
        val now = System.currentTimeMillis()
        if (now - lastFired > 700) { // the callback can fire more than once per swipe
            when (value) {
                SwipeToDismissBoxValue.StartToEnd -> { lastFired = now; vm.setRead(p, !p.read) }
                SwipeToDismissBoxValue.EndToStart -> { lastFired = now; vm.toggleStar(p) }
                else -> {}
            }
        }
        false
    })
    SwipeToDismissBox(
        state = state,
        backgroundContent = {
            val dir = state.dismissDirection
            val color by animateColorAsState(when (dir) {
                SwipeToDismissBoxValue.StartToEnd -> OkColor.copy(alpha = 0.85f)
                SwipeToDismissBoxValue.EndToStart -> StarColor.copy(alpha = 0.9f)
                else -> Color.Transparent
            }, label = "swipe")
            Box(Modifier.fillMaxSize().clip(RoundedCornerShape(16.dp)).background(color).padding(horizontal = 24.dp),
                contentAlignment = if (dir == SwipeToDismissBoxValue.EndToStart) Alignment.CenterEnd else Alignment.CenterStart) {
                Text(
                    when (dir) {
                        SwipeToDismissBoxValue.StartToEnd -> if (p.read) "● Unread" else "✓ Read"
                        SwipeToDismissBoxValue.EndToStart -> if (p.starred) "☆ Unsave" else "★ Save"
                        else -> ""
                    }, color = Color.White, fontWeight = FontWeight.Bold,
                )
            }
        },
    ) { content() }
}

@Composable
private fun EmptyState(st: UiState) {
    val (emoji, text) = when {
        st.query.isNotBlank() -> "🔍" to "No posts match “${st.query}”."
        st.stats?.sources == 0 -> "🌱" to "You are not following anything yet.\nOpen ⋮ → Sources, or import an OPML file in Settings."
        st.filter != PostFilter() -> "🧹" to "Nothing matches these filters."
        st.tab == Tab.TODAY -> "☕" to "Nothing unread to plan from. Pull down to check feeds."
        st.tab == Tab.SAVED -> "⭐" to "Nothing saved yet.\nSwipe a post left, or tap ☆, to keep it here."
        else -> "🎉" to "All caught up. Pull down to check feeds."
    }
    Column(Modifier.fillMaxWidth().padding(vertical = 56.dp, horizontal = 24.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        Text(emoji, fontSize = 48.sp)
        Text(text, textAlign = TextAlign.Center, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 10.dp))
    }
}

// ------------------------------------------------------------------ plan

@Composable
fun PlanHeader(plan: PlanStatus, onRebuild: () -> Unit, onSettings: () -> Unit, showTip: Boolean) {
    // Fixed, deep colours rather than the theme's: Material You picks pastel
    // ones from some wallpapers, and the white text on them was unreadable.
    val brush = if (plan.complete) Brush.linearGradient(listOf(Color(0xFF15803D), Color(0xFF0F766E)))
                else Brush.linearGradient(listOf(Color(0xFF1D4ED8), Color(0xFF7C3AED)))
    Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(20.dp)).background(brush).padding(18.dp)) {
        Column {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("TODAY'S READING", color = Color.White.copy(alpha = 0.8f), style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.Bold)
                    Text(
                        plan.weekday + (plan.topic?.let { " · " + it.replaceFirstChar(Char::uppercase) } ?: ""),
                        color = Color.White, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold,
                    )
                    Text(
                        when {
                            plan.total == 0 -> "Nothing unread to pick from."
                            plan.complete -> "🎉 Done for today. Anything more is a bonus."
                            else -> "about ${plan.minutesLeft} min left"
                        },
                        color = Color.White.copy(alpha = 0.9f), style = MaterialTheme.typography.bodyMedium,
                    )
                }
                if (plan.total > 0) Box(contentAlignment = Alignment.Center) {
                    CircularProgressIndicator(
                        progress = { plan.done.toFloat() / plan.total }, modifier = Modifier.size(68.dp),
                        color = Color.White, trackColor = Color.White.copy(alpha = 0.25f), strokeWidth = 7.dp,
                    )
                    Text("${plan.done}/${plan.total}", color = Color.White, fontWeight = FontWeight.Bold, fontSize = 17.sp)
                }
            }
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 10.dp)) {
                if (plan.streak > 0) {
                    Box(Modifier.clip(RoundedCornerShape(50)).background(Color.White.copy(alpha = 0.2f)).padding(horizontal = 10.dp, vertical = 4.dp)) {
                        Text("🔥 ${plan.streak}-day streak", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                    }
                }
                Spacer(Modifier.weight(1f))
                TextButton(onClick = onRebuild) { Text("↻ Pick again", color = Color.White) }
                TextButton(onClick = onSettings) { Text("⚙ Plan", color = Color.White) }
            }
            if (showTip) {
                Text("Tip: give sources a topic (⋮ → Sources) and pick one per weekday (⋮ → Daily plan) to read one subject a day.",
                    color = Color.White.copy(alpha = 0.85f), style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

// ----------------------------------------------------------------- cards

@Composable
private fun SourceAvatar(p: PostRow, size: Int = 22) {
    val name = p.sourceName.removePrefix("@").ifEmpty { "?" }
    Box(Modifier.size(size.dp).clip(CircleShape).background(colorFor(p.sourceValue)), contentAlignment = Alignment.Center) {
        Text(
            when (p.sourceKind) { Kinds.YOUTUBE -> "▶"; Kinds.MEDIUM_TAG -> "#"; else -> name.first().uppercase() },
            color = Color.White, fontWeight = FontWeight.Bold, fontSize = (size * 0.5).sp,
        )
    }
}

@Composable
private fun MetaLine(p: PostRow, light: Boolean = false) {
    val color = if (light) Color.White.copy(alpha = 0.85f) else MaterialTheme.colorScheme.onSurfaceVariant
    Row(verticalAlignment = Alignment.CenterVertically) {
        SourceAvatar(p)
        Spacer(Modifier.width(7.dp))
        Text(
            listOfNotNull(p.sourceName.ifEmpty { null }, relativeTime(p.published)).joinToString(" · "),
            style = MaterialTheme.typography.labelMedium, color = color, maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f, fill = false),
        )
    }
}

@Composable
private fun TopicTag(topic: String?, minutes: Int?) {
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
        topic?.let {
            val c = colorFor(it)
            Box(Modifier.clip(RoundedCornerShape(6.dp)).background(c.copy(alpha = 0.15f)).padding(horizontal = 7.dp, vertical = 2.dp)) {
                Text("#$it", color = c, style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.SemiBold)
            }
        }
        minutes?.let {
            Text("⏱ $it min", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
private fun HeroCard(p: PostRow, vm: MainViewModel) {
    Card(onClick = { vm.openReader(p.id) }, shape = RoundedCornerShape(20.dp), modifier = Modifier.fillMaxWidth()) {
        Box(Modifier.fillMaxWidth().aspectRatio(16f / 10f)) {
            AsyncImage(model = p.image, contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
            Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(Color.Transparent, Color.Black.copy(alpha = 0.82f)))))
            Column(Modifier.align(Alignment.BottomStart).padding(16.dp)) {
                p.topic?.let {
                    Box(Modifier.clip(RoundedCornerShape(6.dp)).background(colorFor(it)).padding(horizontal = 8.dp, vertical = 2.dp)) {
                        Text("#$it", color = Color.White, style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.Bold)
                    }
                    Spacer(Modifier.height(8.dp))
                }
                Text(p.title, color = Color.White, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold,
                    maxLines = 3, overflow = TextOverflow.Ellipsis)
                Spacer(Modifier.height(8.dp))
                MetaLine(p, light = true)
            }
        }
        CardActions(p, vm, onSwap = null)
    }
}

@Composable
fun PostCard(p: PostRow, number: Int?, vm: MainViewModel, onSwap: (() -> Unit)?) {
    Card(
        onClick = { vm.openReader(p.id) },
        shape = RoundedCornerShape(16.dp),
        modifier = Modifier.fillMaxWidth().alpha(if (p.read && number == null) 0.6f else 1f),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp),
    ) {
        Row(Modifier.padding(start = 14.dp, end = 14.dp, top = 14.dp), verticalAlignment = Alignment.Top) {
            if (number != null) {
                Box(
                    Modifier.size(28.dp).clip(CircleShape)
                        .background(if (p.read) OkColor.copy(alpha = 0.18f) else MaterialTheme.colorScheme.primaryContainer),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(if (p.read) "✓" else "$number", fontWeight = FontWeight.Bold, fontSize = 13.sp,
                        color = if (p.read) OkColor else MaterialTheme.colorScheme.primary)
                }
                Spacer(Modifier.width(10.dp))
            }
            Column(Modifier.weight(1f)) {
                MetaLine(p)
                Spacer(Modifier.height(6.dp))
                Text(p.title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold,
                    maxLines = 3, overflow = TextOverflow.Ellipsis,
                    color = if (p.read && number != null) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface)
                p.summary?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 4.dp))
                }
                if (p.topic != null || p.minutes != null) {
                    Spacer(Modifier.height(8.dp))
                    TopicTag(p.topic, p.minutes)
                }
            }
            p.image?.let {
                Spacer(Modifier.width(12.dp))
                AsyncImage(model = thumbUrl(it), contentDescription = null, contentScale = ContentScale.Crop,
                    modifier = Modifier.size(76.dp).clip(RoundedCornerShape(12.dp)))
            }
        }
        CardActions(p, vm, onSwap)
    }
}

@Composable
private fun CardActions(p: PostRow, vm: MainViewModel, onSwap: (() -> Unit)?) {
    Row(Modifier.fillMaxWidth().padding(end = 4.dp), horizontalArrangement = Arrangement.End, verticalAlignment = Alignment.CenterVertically) {
        if (p.note != null) Text("📝", modifier = Modifier.padding(start = 14.dp).weight(1f))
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

@Composable
private fun NoteCard(n: Note, onClick: () -> Unit) {
    OutlinedButton(onClick = onClick, shape = RoundedCornerShape(14.dp), modifier = Modifier.fillMaxWidth(),
        contentPadding = PaddingValues(14.dp)) {
        Column(Modifier.fillMaxWidth()) {
            Text("📝 " + n.title, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(n.note, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface,
                modifier = Modifier.padding(top = 4.dp))
        }
    }
}

/** Medium's CDN serves any width; a thumbnail does not need the 2600px original. */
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
