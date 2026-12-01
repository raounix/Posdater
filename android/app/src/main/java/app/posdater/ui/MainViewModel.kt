package app.posdater.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import app.posdater.data.AppSettings
import app.posdater.data.DesktopSync
import app.posdater.data.PostFilter
import app.posdater.data.TopicStat
import app.posdater.data.ImportReport
import app.posdater.data.Note
import app.posdater.data.PlanSettings
import app.posdater.data.PlanStatus
import app.posdater.data.PostRow
import app.posdater.data.Repo
import app.posdater.data.Rule
import app.posdater.data.Scope
import app.posdater.data.SourceRow
import app.posdater.data.Stats
import app.posdater.data.SyncProgress
import app.posdater.work.Scheduler
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.time.LocalDate

enum class Tab(val label: String) { TODAY("Today"), UNREAD("Unread"), ALL("All"), SAVED("Saved"), STATS("Stats") }

data class DesktopState(
    val paired: Boolean = false,
    val address: String = "",
    val lastSync: String? = null,
    val lastError: String? = null,
    val busy: Boolean = false,
)
enum class Screen { MAIN, SOURCES, FILTERS, PLAN, SETTINGS }

data class UiState(
    val tab: Tab = Tab.TODAY,
    val screen: Screen = Screen.MAIN,
    val loading: Boolean = true,
    val posts: List<PostRow> = emptyList(),
    val plan: PlanStatus? = null,
    val notes: List<Note> = emptyList(),
    val stats: Stats? = null,
    val sources: List<SourceRow> = emptyList(),
    val rules: List<Rule> = emptyList(),
    val topics: List<String> = emptyList(),
    val activity: List<Pair<LocalDate, Int>> = emptyList(),
    val query: String = "",
    val searchOpen: Boolean = false,
    val sourceFilter: Long? = null,
    val sync: SyncProgress? = null,
    val reader: PostRow? = null,
    val followPrefill: String? = null,
    val planSettings: PlanSettings = PlanSettings(),
    val appSettings: AppSettings = AppSettings(),
    val filter: PostFilter = PostFilter(),
    val topicStats: List<TopicStat> = emptyList(),
    val heat: List<Pair<LocalDate, Int>> = emptyList(),
    val desktop: DesktopState = DesktopState(),
    val streak: Int = 0,
) {
    val planView: Boolean get() = tab == Tab.TODAY && query.isBlank() && sourceFilter == null && filter.topic == null
}

data class UiMessage(val text: String, val actionLabel: String? = null, val action: (() -> Unit)? = null)

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val _state = MutableStateFlow(UiState())
    val state = _state.asStateFlow()
    private val _messages = MutableSharedFlow<UiMessage>(extraBufferCapacity = 8)
    val messages = _messages.asSharedFlow()

    private val store get() = Repo.store

    init {
        Repo.init(app)
        _state.update { it.copy(planSettings = Repo.planSettings(), appSettings = Repo.appSettings()) }
        reload()
    }

    private fun say(text: String, actionLabel: String? = null, action: (() -> Unit)? = null) {
        _messages.tryEmit(UiMessage(text, actionLabel, action))
    }

    private fun launchIo(block: suspend () -> Unit) = viewModelScope.launch {
        try {
            block()
        } catch (e: Exception) {
            say(e.message ?: e.javaClass.simpleName)
        }
    }

    // --------------------------------------------------------------- data

    fun reload() = viewModelScope.launch {
        // A topic can vanish under the filter (renamed here, or by a desktop
        // sync); its chip would be gone too, leaving no way to clear it.
        _state.value.filter.topic?.takeIf { it.isNotEmpty() }?.let { t ->
            val exists = withContext(Dispatchers.IO) { t in store.topics() }
            if (!exists) _state.update { it.copy(filter = it.filter.copy(topic = null)) }
        }
        val s = _state.value
        val loaded = withContext(Dispatchers.IO) {
            val plan = if (s.planView) Repo.buildPlan() else null
            val scope = when (s.tab) {
                Tab.TODAY, Tab.UNREAD, Tab.STATS -> Scope.UNREAD
                Tab.ALL -> Scope.ALL
                Tab.SAVED -> Scope.STARRED
            }
            Loaded(
                posts = when {
                    plan != null -> plan.items
                    s.tab == Tab.STATS -> emptyList()
                    else -> store.search(s.query, scope, s.sourceFilter, filter = s.filter)
                },
                plan = plan,
                notes = if (plan != null) store.notes(7) else emptyList(),
                stats = store.stats(),
                sources = store.sourceCounts(),
                rules = store.rules(),
                topics = store.topics(),
                activity = store.activity(14),
                topicStats = if (s.tab == Tab.STATS) store.topicStats(30) else emptyList(),
                heat = if (s.tab == Tab.STATS) store.activity(7 * 12) else emptyList(),
                streak = if (s.tab == Tab.STATS) Repo.planStatus().streak else 0,
                desktop = DesktopState(
                    paired = DesktopSync.config() != null,
                    address = DesktopSync.config()?.address ?: "",
                    lastSync = DesktopSync.lastSync(),
                    lastError = DesktopSync.lastError(),
                    busy = _state.value.desktop.busy,
                ),
            )
        }
        _state.update {
            it.copy(loading = false, posts = loaded.posts, plan = loaded.plan, notes = loaded.notes,
                stats = loaded.stats, sources = loaded.sources, rules = loaded.rules, topics = loaded.topics,
                activity = loaded.activity, topicStats = loaded.topicStats, heat = loaded.heat,
                streak = loaded.streak, desktop = loaded.desktop.copy(busy = it.desktop.busy))
        }
    }

    private data class Loaded(
        val posts: List<PostRow>, val plan: PlanStatus?, val notes: List<Note>, val stats: Stats,
        val sources: List<SourceRow>, val rules: List<Rule>, val topics: List<String>,
        val activity: List<Pair<LocalDate, Int>>, val topicStats: List<TopicStat>,
        val heat: List<Pair<LocalDate, Int>>, val streak: Int, val desktop: DesktopState,
    )

    fun setFilter(f: PostFilter) {
        _state.update { it.copy(filter = f, tab = if (f.topic != null && it.tab == Tab.TODAY) Tab.UNREAD else it.tab) }
        reload()
    }

    // ------------------------------------------------------------ desktop

    fun pairDesktop(address: String, code: String) = launchIo {
        _state.update { it.copy(desktop = it.desktop.copy(busy = true)) }
        try {
            say(DesktopSync.pair(address, code))
            syncDesktopNow(quiet = false)
        } finally {
            _state.update { it.copy(desktop = it.desktop.copy(busy = false)) }
            reload()
        }
    }

    fun syncDesktopNow(quiet: Boolean = false) = launchIo {
        if (DesktopSync.config() == null) return@launchIo
        _state.update { it.copy(desktop = it.desktop.copy(busy = true)) }
        try {
            val r = DesktopSync.sync()
            if (!quiet) say("Synced with desktop · sent ${r.sent}, ${r.applied} change(s) here")
        } catch (e: Exception) {
            if (!quiet) say("Desktop sync failed: ${e.message}")
        } finally {
            _state.update { it.copy(desktop = it.desktop.copy(busy = false)) }
            reload()
        }
    }

    /** On opening the app: a quiet sync when on the desktop's network, at most every 5 minutes. */
    fun maybeSyncDesktop() {
        if (DesktopSync.config() == null || _state.value.desktop.busy) return
        val last = DesktopSync.lastSync()?.let { runCatching { java.time.Instant.parse(it) }.getOrNull() }
        if (last == null || java.time.Duration.between(last, java.time.Instant.now()).toMinutes() >= 5) syncDesktopNow(quiet = true)
    }

    fun forgetDesktop() = launchIo {
        withContext(Dispatchers.IO) { DesktopSync.forget() }
        say("Unpaired from the desktop")
        reload()
    }

    fun selectTab(tab: Tab) {
        _state.update { it.copy(tab = tab, screen = Screen.MAIN) }
        reload()
    }

    fun openScreen(screen: Screen) = _state.update { it.copy(screen = screen) }

    fun setSearchOpen(open: Boolean) {
        _state.update { it.copy(searchOpen = open, query = if (open) it.query else "") }
        if (!open) reload()
    }

    fun setQuery(q: String) {
        _state.update { it.copy(query = q) }
        reload()
    }

    fun setSourceFilter(id: Long?) {
        _state.update { it.copy(sourceFilter = id, tab = if (id != null && it.tab == Tab.TODAY) Tab.UNREAD else it.tab, screen = Screen.MAIN) }
        reload()
    }

    // --------------------------------------------------------------- sync

    fun sync() {
        if (Repo.isSyncing) return
        launchIo {
            try {
                val report = Repo.sync { p -> _state.update { it.copy(sync = p) } }
                withContext(Dispatchers.IO) { store.markNotified() }
                val errs = if (report.errors.isNotEmpty()) " · ${report.errors.size} feed error(s)" else ""
                say(if (report.new.isNotEmpty()) "${report.new.size} new post(s)$errs" else "Nothing new$errs")
            } finally {
                _state.update { it.copy(sync = null) }
                reload()
            }
        }
    }

    fun syncSource(id: Long) = launchIo {
        val (n, error) = Repo.syncSource(id)
        say(error ?: if (n > 0) "$n new" else "Nothing new")
        reload()
    }

    // -------------------------------------------------------------- posts

    fun setRead(p: PostRow, read: Boolean) = launchIo {
        withContext(Dispatchers.IO) { if (read) store.markRead(listOf(p.guid)) else store.markUnread(listOf(p.guid)) }
        val before = _state.value.plan
        _state.update { st -> st.copy(reader = st.reader?.let { if (it.guid == p.guid) it.copy(read = read) else it }) }
        reload().join()
        val after = _state.value.plan
        if (after != null && after.complete && before != null && !before.complete) say("🎉 Done for today. Anything more is a bonus.")
    }

    fun toggleStar(p: PostRow) = launchIo {
        val on = !p.starred
        withContext(Dispatchers.IO) { store.setStarred(listOf(p.guid), on) }
        _state.update { st -> st.copy(reader = st.reader?.let { if (it.guid == p.guid) it.copy(starred = on) else it }) }
        say(if (on) "Saved for later" else "Removed from saved")
        reload()
    }

    fun hide(p: PostRow) = launchIo {
        withContext(Dispatchers.IO) { store.hide(listOf(p.guid)) }
        if (_state.value.reader?.guid == p.guid) closeReader()
        reload()
        say("Post removed", "Undo") {
            launchIo { withContext(Dispatchers.IO) { store.unhide(listOf(p.guid)) }; reload() }
        }
    }

    fun swap(p: PostRow) = launchIo {
        withContext(Dispatchers.IO) { Repo.replaceInPlan(p.guid) }
        reload()
    }

    fun rebuildPlan() = launchIo {
        withContext(Dispatchers.IO) { Repo.buildPlan(rebuild = true) }
        say("New picks for today")
        reload()
    }

    fun markAllRead() = launchIo {
        val n = withContext(Dispatchers.IO) { store.markAllRead() }
        say("$n post(s) marked read")
        reload()
    }

    fun surprise() = launchIo {
        val id = withContext(Dispatchers.IO) { store.randomUnread() }
        if (id == null) say("Nothing unread — you are all caught up") else openReader(id)
    }

    // ------------------------------------------------------------- reader

    fun openReader(id: Long) = launchIo {
        val post = withContext(Dispatchers.IO) { store.getPost(id) } ?: return@launchIo say("That post is gone.")
        _state.update { it.copy(reader = post) }
        // Opening it is reading it.
        if (!post.read) setRead(post, true)
    }

    fun closeReader() = _state.update { it.copy(reader = null) }

    /** The post before/after the open one in the current list, or null. */
    fun neighbour(step: Int): PostRow? {
        val st = _state.value
        val current = st.reader ?: return null
        val i = st.posts.indexOfFirst { it.guid == current.guid }
        return if (i == -1) st.posts.firstOrNull() else st.posts.getOrNull(i + step)
    }

    fun step(step: Int) {
        val n = neighbour(step)
        if (n == null) say(if (step > 0) "That was the last one" else "That was the first one") else openReader(n.id)
    }

    fun saveNote(p: PostRow, text: String) = launchIo {
        if (text.trim() == (p.note ?: "")) return@launchIo
        withContext(Dispatchers.IO) { store.setNote(p.id, text) }
        _state.update { st -> st.copy(reader = st.reader?.let { if (it.id == p.id) it.copy(note = text.trim().ifEmpty { null }) else it }) }
        say(if (text.isBlank()) "Note removed" else "Note saved")
        reload()
    }

    // ------------------------------------------------------------ sources

    fun prefillFollow(text: String?) = _state.update { it.copy(followPrefill = text, screen = if (text != null) Screen.SOURCES else it.screen) }

    fun follow(kind: String, value: String, backfill: Boolean, done: (Boolean) -> Unit) = launchIo {
        var ok = false
        try {
            val r = Repo.follow(kind, value, backfill)
            ok = true
            say(r.warning ?: if (r.pending > 0) "Following ${r.source.display} — ${r.pending} unread"
                             else "Following ${r.source.display} — ${r.seeded} marked as seen")
            _state.update { it.copy(followPrefill = null) }
            reload()
        } finally {
            done(ok)
        }
    }

    fun unfollow(s: SourceRow) = launchIo {
        withContext(Dispatchers.IO) { store.removeSource(s.id) }
        if (_state.value.sourceFilter == s.id) _state.update { it.copy(sourceFilter = null) }
        say("Unfollowed ${s.display}")
        reload()
    }

    fun setTopic(s: SourceRow, topic: String) = launchIo {
        withContext(Dispatchers.IO) { store.setSourceTopic(s.id, topic) }
        reload()
    }

    // -------------------------------------------------------------- rules

    fun addRule(action: String, pattern: String, sourceId: Long?) = launchIo {
        val swept = withContext(Dispatchers.IO) {
            store.addRule(action, pattern, sourceId)
            Repo.applyRulesToUnread()
        }
        say(if (swept > 0) "Filter added — $swept unread post(s) cleared" else "Filter added")
        reload()
    }

    fun removeRule(r: Rule) = launchIo {
        withContext(Dispatchers.IO) { store.removeRule(r.id) }
        say("Filter removed. Posts it already filtered stay read.")
        reload()
    }

    // ----------------------------------------------------------- settings

    fun savePlanSettings(s: PlanSettings) = launchIo {
        withContext(Dispatchers.IO) { Repo.savePlanSettings(s) }
        _state.update { it.copy(planSettings = s) }
        Scheduler.schedulePlan(getApplication(), reminder = false)
        Scheduler.schedulePlan(getApplication(), reminder = true)
        say("Plan saved. Use “Pick again” to apply it to today.")
        reload()
    }

    fun saveAppSettings(s: AppSettings) = launchIo {
        val old = _state.value.appSettings
        withContext(Dispatchers.IO) { Repo.saveAppSettings(s) }
        _state.update { it.copy(appSettings = s) }
        if (old.syncHours != s.syncHours) Scheduler.scheduleSync(getApplication())
    }

    suspend fun exportOpml(): String = withContext(Dispatchers.IO) { Repo.exportOpml() }

    fun importOpml(text: String, backfill: Boolean) = launchIo {
        val r: ImportReport = withContext(Dispatchers.IO) { Repo.importOpml(text, backfill) }
        say("${r.added.size} added, ${r.existing} already followed" +
            (if (r.invalid.isNotEmpty()) ", ${r.invalid.size} skipped" else "") +
            (if (r.added.isNotEmpty()) ". Sync to fetch them." else "."))
        reload()
    }
}
