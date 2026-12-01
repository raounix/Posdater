package app.posdater.data

import android.content.Context
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Collections
import java.util.concurrent.atomic.AtomicInteger
import javax.xml.parsers.DocumentBuilderFactory

data class AppSettings(
    val syncHours: Int = 3,
    val notifyNew: Boolean = true,
    val notifyPlan: Boolean = true,
    val theme: String = "system", // system | light | dark
) {
    fun toJson(): String = JSONObject().apply {
        put("sync_hours", syncHours); put("notify_new", notifyNew); put("notify_plan", notifyPlan); put("theme", theme)
    }.toString()

    companion object {
        fun fromJson(raw: String?): AppSettings = try {
            val o = JSONObject(raw ?: "{}")
            AppSettings(o.optInt("sync_hours", 3), o.optBoolean("notify_new", true),
                o.optBoolean("notify_plan", true), o.optString("theme", "system"))
        } catch (_: Exception) { AppSettings() }
    }
}

data class SyncProgress(val done: Int, val total: Int, val current: String, val new: Int)
data class SyncReport(val fetched: Int, val new: List<Post>, val errors: List<Pair<String, String>>)
data class FollowResult(val source: Source, val seeded: Int, val pending: Int, val warning: String?)
data class ImportReport(val added: List<String>, val existing: Int, val invalid: List<String>)

/** The app's core: what posdater/service.py and posdater/plan.py do on the server. */
object Repo {
    lateinit var store: Store
        private set

    fun init(context: Context) {
        if (!::store.isInitialized) store = Store(context.applicationContext)
    }

    private val syncLock = Mutex()
    private const val WORKERS = 4

    val isSyncing: Boolean get() = syncLock.isLocked

    // ---------------------------------------------------------------- sync

    /**
     * Record posts. Returns only the genuinely new and wanted ones: a source
     * still waiting to be seeded (OPML import) records its backlog as seen, and
     * posts a rule filters out are stored as seen so they are not re-judged.
     */
    private fun ingest(posts: List<Post>, rules: List<Rule>, unseeded: Set<Long>): List<Post> {
        var rest = posts
        val backlog = rest.filter { it.sourceId in unseeded }
        if (backlog.isNotEmpty()) {
            store.ingest(backlog, markSeen = true)
            rest = rest.filter { it.sourceId !in unseeded }
        }
        val (kept, filtered) = Rules.split(rest, rules)
        if (filtered.isNotEmpty()) store.ingest(filtered, markSeen = true)
        return store.ingest(kept)
    }

    /** Fetch every source, a few at a time, and store what is new. One pass at a time. */
    suspend fun sync(onProgress: (SyncProgress) -> Unit = {}): SyncReport = syncLock.withLock {
        withContext(Dispatchers.IO) {
            val sources = store.sources()
            val rules = store.rules()
            val unseeded = store.unseededIds()
            val fetcher = Fetcher()
            val gate = Semaphore(WORKERS)
            val fresh = Collections.synchronizedList(mutableListOf<Post>())
            val errors = Collections.synchronizedList(mutableListOf<Pair<String, String>>())
            val fetched = AtomicInteger()
            val done = AtomicInteger()
            onProgress(SyncProgress(0, sources.size, "", 0))
            coroutineScope {
                sources.map { s ->
                    async {
                        gate.withPermit {
                            val error = try {
                                val posts = FeedParser.parse(fetcher.get(s.feedUrl)).map { it.copy(sourceId = s.id) }
                                fetched.addAndGet(posts.size)
                                fresh.addAll(ingest(posts, rules, unseeded))
                                null
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                e.message ?: e.javaClass.simpleName
                            }
                            store.recordOutcome(s.id, error)
                            if (error == null && s.id in unseeded) store.markSeeded(s.id)
                            if (error != null) errors += s.display to error
                            onProgress(SyncProgress(done.incrementAndGet(), sources.size, s.display, fresh.size))
                        }
                    }
                }.awaitAll()
            }
            planSettings().expireDays.takeIf { it > 0 }?.let(store::expireUnread)
            store.prune()
            store.setMeta("last_sync", Instant.now().toString())
            SyncReport(fetched.get(), fresh.toList(), errors.toList())
        }
    }

    suspend fun syncSource(id: Long): Pair<Int, String?> = withContext(Dispatchers.IO) {
        val s = store.sourceById(id) ?: return@withContext 0 to "No such source."
        val unseeded = store.unseededIds()
        try {
            val posts = FeedParser.parse(Fetcher().get(s.feedUrl)).map { it.copy(sourceId = s.id) }
            val fresh = ingest(posts, store.rules(), unseeded)
            store.recordOutcome(s.id, null)
            if (s.id in unseeded) store.markSeeded(s.id)
            fresh.size to null
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            store.recordOutcome(s.id, e.message)
            0 to (e.message ?: e.javaClass.simpleName)
        }
    }

    /**
     * Follow a source. The posts already in its feed are recorded as seen unless
     * [backfill], so following a busy tag does not dump its backlog on you.
     */
    suspend fun follow(kind: String, value: String, backfill: Boolean): FollowResult = withContext(Dispatchers.IO) {
        val fetcher = Fetcher()
        var v = value.trim()
        if (kind == Kinds.YOUTUBE) youtubePageUrl(v)?.let { v = fetcher.resolveYoutubeChannel(it) }
        if (kind == Kinds.RSS) v = fetcher.discoverFeedUrl(normalize(kind, v).second)
        val source = store.addSource(kind, v)
        val posts = try {
            FeedParser.parse(fetcher.get(source.feedUrl)).map { it.copy(sourceId = source.id) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            store.recordOutcome(source.id, e.message)
            return@withContext FollowResult(source, 0, 0, "Its feed did not respond (${e.message}); it will be tried on the next sync.")
        }
        store.recordOutcome(source.id, null)
        if (!backfill) {
            FollowResult(source, store.ingest(posts, markSeen = true).size, 0, null)
        } else {
            val fresh = ingest(posts, store.rules(), emptySet())
            FollowResult(source, posts.size - fresh.size, fresh.size, null)
        }
    }

    fun applyRulesToUnread(): Int {
        val rules = store.rules()
        if (rules.isEmpty()) return 0
        val (_, filtered) = Rules.split(store.unreadForFiltering(), rules)
        return store.markFiltered(filtered.map { it.guid })
    }

    // ---------------------------------------------------------------- OPML

    private fun xmlAttr(s: String) = s.replace("&", "&amp;").replace("\"", "&quot;").replace("<", "&lt;").replace(">", "&gt;")

    fun exportOpml(): String {
        val date = DateTimeFormatter.RFC_1123_DATE_TIME.format(Instant.now().atOffset(ZoneOffset.UTC))
        val sb = StringBuilder()
        sb.append("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<opml version=\"2.0\">\n  <head>\n")
        sb.append("    <title>Posdater subscriptions</title>\n    <dateCreated>$date</dateCreated>\n  </head>\n  <body>\n")
        for ((kind, items) in store.sources().groupBy { it.kind }) {
            sb.append("    <outline text=\"${xmlAttr(Kinds.LABELS[kind] ?: kind)}\">\n")
            for (s in items) {
                val name = xmlAttr(s.value)
                sb.append("      <outline type=\"rss\" text=\"$name\" title=\"$name\" xmlUrl=\"${xmlAttr(s.feedUrl)}\" posdaterKind=\"$kind\"/>\n")
            }
            sb.append("    </outline>\n")
        }
        sb.append("  </body>\n</opml>\n")
        return sb.toString()
    }

    /** Follow every feed in an OPML file without fetching them now; the next sync seeds them. */
    fun importOpml(text: String, backfill: Boolean): ImportReport {
        require(text.length <= 2 * 1024 * 1024) { "That OPML file is larger than 2 MB." }
        require("<!ENTITY" !in text && "<!DOCTYPE" !in text) { "OPML with a DOCTYPE or entity declarations is not accepted." }
        val root = try {
            DocumentBuilderFactory.newInstance().newDocumentBuilder()
                .parse(ByteArrayInputStream(text.toByteArray())).documentElement
        } catch (e: Exception) {
            throw IllegalArgumentException("Not a valid OPML file: ${e.message}")
        }
        require(root.nodeName.equals("opml", ignoreCase = true)) { "Not an OPML file." }
        val added = mutableListOf<String>()
        val invalid = mutableListOf<String>()
        var existing = 0
        val outlines = root.getElementsByTagName("outline")
        for (i in 0 until outlines.length) {
            val el = outlines.item(i) as org.w3c.dom.Element
            val url = el.getAttribute("xmlUrl").ifEmpty { el.getAttribute("xmlurl") }
            if (url.isEmpty()) continue
            try {
                val (kind, value) = fromFeedUrl(url)
                if (store.findSource(kind, value) != null) { existing++; continue }
                added += store.addSource(kind, value, seeded = backfill).display
            } catch (e: Exception) {
                invalid += "$url: ${e.message}"
            }
        }
        return ImportReport(added, existing, invalid)
    }

    // ------------------------------------------------------------ settings

    fun appSettings() = AppSettings.fromJson(store.getMeta("app_settings"))
    fun saveAppSettings(s: AppSettings) = store.setMeta("app_settings", s.toJson())
    fun planSettings() = PlanSettings.fromJson(store.getMeta("plan_settings"))
    fun savePlanSettings(s: PlanSettings, changedAt: Long = System.currentTimeMillis()) {
        store.setMeta("plan_settings", s.toJson())
        store.setMeta("plan_settings_changed", changedAt.toString())
    }

    // ---------------------------------------------------------- daily plan

    private val planLock = Any()

    /**
     * Make sure [day] has a plan, then return its status. Idempotent: an
     * existing plan is kept unless [rebuild], which keeps what you already read
     * today and re-picks the rest.
     */
    fun buildPlan(day: LocalDate = LocalDate.now(), rebuild: Boolean = false): PlanStatus = synchronized(planLock) {
        val key = day.toString()
        val s = planSettings()
        if (s.expireDays > 0) store.expireUnread(s.expireDays)
        if (rebuild || !store.hasPlan(key)) {
            val topic = s.topicFor(day)
            val topicIds = topic?.let { store.sourceIdsForTopic(it) }
            val current = store.planItems(key)
            val kept = if (rebuild) current.filter { it.read }.map { it.guid } else emptyList()
            // Do not offer again what an earlier plan this week offered and you skipped.
            val offered = store.plannedGuids(day.minusDays(7).toString()) - kept.toSet() +
                (if (rebuild) current.map { it.guid } else emptyList())
            val candidates = store.planCandidates()
            val need = (s.size - kept.size).coerceAtLeast(0)
            var fresh = if (need > 0) Planner.pick(candidates, need, s, topicIds, offered + kept) else emptyList()
            if (fresh.size < need) fresh = fresh + Planner.pick(candidates, need - fresh.size, s, topicIds, kept.toSet() + fresh)
            // Automatic plans are stamped with the start of their day, rebuilds
            // with now: synced with the desktop, a rebuild wins, and two
            // automatic plans of one day tie (the desktop's is kept).
            val dayStart = day.atStartOfDay(java.time.ZoneId.systemDefault()).toInstant().toEpochMilli()
            if (kept.isNotEmpty() || fresh.isNotEmpty()) store.savePlan(key, kept + fresh, topic, if (rebuild) null else dayStart)
        }
        planStatus(day)
    }

    fun replaceInPlan(guid: String, day: LocalDate = LocalDate.now()): PlanStatus = synchronized(planLock) {
        val key = day.toString()
        val s = planSettings()
        val topicIds = s.topicFor(day)?.let { store.sourceIdsForTopic(it) }
        val current = store.planItems(key).map { it.guid }.toSet()
        require(guid in current) { "That post is not in the plan." }
        val candidates = store.planCandidates()
        val choice = Planner.pick(candidates, 1, s, topicIds, current + store.plannedGuids(day.minusDays(7).toString()))
            .ifEmpty { Planner.pick(candidates, 1, s, topicIds, current) }
        require(choice.isNotEmpty()) { "Nothing else unread to swap in." }
        store.replaceInPlan(key, guid, choice.first())
        planStatus(day)
    }

    fun planStatus(day: LocalDate = LocalDate.now()): PlanStatus {
        val key = day.toString()
        val items = store.planItems(key)
        val done = items.count { it.read }
        return PlanStatus(
            day = day,
            topic = store.planTopic(key) ?: planSettings().topicFor(day),
            items = items,
            done = done,
            total = items.size,
            complete = items.isNotEmpty() && done == items.size,
            minutesLeft = items.filter { !it.read }.sumOf { it.minutes ?: 5 },
            streak = Planner.streak(store.planDays(key), day),
        )
    }
}
