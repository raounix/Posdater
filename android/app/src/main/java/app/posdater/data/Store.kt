package app.posdater.data

import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.temporal.ChronoUnit

data class PostRow(
    val id: Long,
    val guid: String,
    val title: String,
    val url: String,
    val author: String?,
    val published: String?,
    val read: Boolean,
    val starred: Boolean,
    val hidden: Boolean,
    val summary: String?,
    val image: String?,
    val hasContent: Boolean,
    val bodyChars: Int?,
    val sourceId: Long?,
    val sourceKind: String?,
    val sourceValue: String?,
    val note: String?,
    val content: String? = null,
    val topic: String? = null,
) {
    val minutes: Int? get() = Html.minutes(bodyChars)
    val sourceName: String get() = prettySource(sourceKind, sourceValue)
}

data class SourceRow(
    val id: Long, val kind: String, val value: String, val topic: String?,
    val lastChecked: String?, val failures: Int, val lastError: String?,
    val unread: Int, val total: Int,
) {
    val display: String get() = prettySource(kind, value)
}

data class Stats(val sources: Int, val posts: Int, val unread: Int, val starred: Int, val hidden: Int)

data class Note(val id: Long, val title: String, val note: String, val noteAt: String, val sourceValue: String?)

enum class Scope { UNREAD, ALL, STARRED, HIDDEN }

enum class Period(val label: String, val days: Long?) {
    ANY("Any time", null), TODAY("Today", 1), WEEK("This week", 7), MONTH("This month", 30)
}
enum class Length(val label: String) { ANY("Any length"), QUICK("Quick (≤ 7 min)"), LONG("Long reads"), FULL("Full text only") }
enum class Sort(val label: String) { NEWEST("Newest"), OLDEST("Oldest"), SHORTEST("Shortest first") }

/** What the list is narrowed to, beyond the tab and the search box. */
data class PostFilter(
    /** null = every topic, "" = sources without a topic. */
    val topic: String? = null,
    /** null = every kind; "medium" covers the three Medium kinds. */
    val kind: String? = null,
    val period: Period = Period.ANY,
    val length: Length = Length.ANY,
    val withImage: Boolean = false,
    val sort: Sort = Sort.NEWEST,
) {
    /** Filters set in the sheet (topic has its own chips). */
    val advancedCount: Int get() =
        listOf(kind != null, period != Period.ANY, length != Length.ANY, withImage, sort != Sort.NEWEST).count { it }
}

data class TopicStat(val topic: String?, val read: Int, val unread: Int)

/**
 * SQLite store. Same invariants as posdater/store.py:
 *
 * - posts.guid is globally unique, so a post under three followed tags is
 *   stored (and notified) once;
 * - a removed post is kept as a hidden tombstone, so the next fetch cannot
 *   add it back.
 */
class Store(context: Context) : SQLiteOpenHelper(context, "posdater.db", null, 2) {

    companion object {
        /** Epoch ms, computed by SQLite so triggers can stamp rows themselves. */
        const val NOW_MS = "CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER)"

        /**
         * Change tracking for desktop sync -- the same triggers as
         * posdater/store.py. An update that sets changed_at itself (sync
         * applying a remote change) is left alone, so changes do not bounce.
         */
        val SYNC_SCHEMA = listOf(
            """CREATE TABLE IF NOT EXISTS tombstones (kind TEXT NOT NULL, key TEXT NOT NULL,
                changed_at INTEGER NOT NULL, PRIMARY KEY (kind, key)) WITHOUT ROWID""",
            "CREATE TABLE IF NOT EXISTS plan_days (day TEXT PRIMARY KEY, changed_at INTEGER NOT NULL) WITHOUT ROWID",
            "CREATE INDEX IF NOT EXISTS idx_posts_changed ON posts(changed_at)",
            """CREATE TRIGGER IF NOT EXISTS posts_ins_stamp AFTER INSERT ON posts WHEN NEW.changed_at IS NULL
               BEGIN UPDATE posts SET changed_at = $NOW_MS WHERE rowid = NEW.rowid; END""",
            """CREATE TRIGGER IF NOT EXISTS posts_upd_stamp AFTER UPDATE OF read, starred, hidden, note ON posts
               WHEN NEW.changed_at IS OLD.changed_at
                AND (NEW.read IS NOT OLD.read OR NEW.starred IS NOT OLD.starred
                     OR NEW.hidden IS NOT OLD.hidden OR NEW.note IS NOT OLD.note)
               BEGIN UPDATE posts SET changed_at = $NOW_MS WHERE rowid = NEW.rowid; END""",
            """CREATE TRIGGER IF NOT EXISTS sources_ins_stamp AFTER INSERT ON sources
               BEGIN
                 UPDATE sources SET changed_at = COALESCE(NEW.changed_at, $NOW_MS) WHERE id = NEW.id;
                 DELETE FROM tombstones WHERE kind = 'source' AND key = NEW.kind || ':' || NEW.value;
               END""",
            """CREATE TRIGGER IF NOT EXISTS sources_upd_stamp AFTER UPDATE OF topic ON sources
               WHEN NEW.changed_at IS OLD.changed_at AND NEW.topic IS NOT OLD.topic
               BEGIN UPDATE sources SET changed_at = $NOW_MS WHERE id = NEW.id; END""",
            """CREATE TRIGGER IF NOT EXISTS sources_del_tomb AFTER DELETE ON sources
               BEGIN INSERT OR REPLACE INTO tombstones (kind, key, changed_at)
                     VALUES ('source', OLD.kind || ':' || OLD.value, $NOW_MS); END""",
            """CREATE TRIGGER IF NOT EXISTS rules_ins_stamp AFTER INSERT ON rules WHEN NEW.changed_at IS NULL
               BEGIN UPDATE rules SET changed_at = $NOW_MS WHERE id = NEW.id; END""",
            """CREATE TRIGGER IF NOT EXISTS rules_del_tomb AFTER DELETE ON rules
               BEGIN INSERT OR REPLACE INTO tombstones (kind, key, changed_at)
                 VALUES ('rule', OLD.action || '|' || OLD.pattern || '|' || COALESCE(
                   (SELECT kind || ':' || value FROM sources WHERE id = OLD.source_id),
                   CASE WHEN OLD.source_id IS NULL THEN '' ELSE '?' END), $NOW_MS); END""",
        )
    }

    override fun onConfigure(db: SQLiteDatabase) {
        db.setForeignKeyConstraintsEnabled(true)
        db.enableWriteAheadLogging()
    }

    override fun onCreate(db: SQLiteDatabase) {
        listOf(
            """CREATE TABLE sources (
                id INTEGER PRIMARY KEY, kind TEXT NOT NULL, value TEXT NOT NULL,
                added_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
                last_checked TEXT, failures INTEGER NOT NULL DEFAULT 0, last_error TEXT,
                seeded INTEGER NOT NULL DEFAULT 1, topic TEXT,
                UNIQUE(kind, value))""",
            """CREATE TABLE posts (
                guid TEXT PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL,
                author TEXT, published TEXT,
                source_id INTEGER REFERENCES sources(id) ON DELETE SET NULL,
                first_seen TEXT NOT NULL,
                read INTEGER NOT NULL DEFAULT 0, hidden INTEGER NOT NULL DEFAULT 0,
                summary TEXT, content TEXT, image TEXT,
                starred INTEGER NOT NULL DEFAULT 0, starred_at TEXT,
                read_at TEXT, note TEXT, note_at TEXT,
                notified INTEGER NOT NULL DEFAULT 0)""",
            """CREATE TABLE rules (
                id INTEGER PRIMARY KEY,
                action TEXT NOT NULL CHECK (action IN ('mute','require')),
                pattern TEXT NOT NULL,
                source_id INTEGER REFERENCES sources(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                UNIQUE(action, pattern, source_id))""",
            """CREATE TABLE plan (
                day TEXT NOT NULL,
                guid TEXT NOT NULL REFERENCES posts(guid) ON DELETE CASCADE,
                position INTEGER NOT NULL, topic TEXT,
                PRIMARY KEY (day, guid)) WITHOUT ROWID""",
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID",
            "CREATE INDEX idx_posts_unread ON posts(read, published DESC)",
            "CREATE INDEX idx_posts_starred ON posts(starred, starred_at DESC)",
            "CREATE INDEX idx_posts_read_at ON posts(read_at)",
        ).forEach(db::execSQL)
        addSyncColumns(db, existingRowsStamp = null)
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        // v2: change tracking for desktop sync. Rows from before it are
        // stamped 1 ms after the epoch: the first sync carries them, any real
        // edit since wins over them.
        if (oldVersion < 2) addSyncColumns(db, existingRowsStamp = 1L)
    }

    private fun addSyncColumns(db: SQLiteDatabase, existingRowsStamp: Long?) {
        for (table in listOf("posts", "sources", "rules")) {
            db.execSQL("ALTER TABLE $table ADD COLUMN changed_at INTEGER")
            if (existingRowsStamp != null) db.execSQL("UPDATE $table SET changed_at = $existingRowsStamp")
        }
        SYNC_SCHEMA.forEach(db::execSQL)
    }

    private fun now() = Instant.now().truncatedTo(ChronoUnit.SECONDS).toString()

    private inline fun <T> Cursor.all(row: (Cursor) -> T): List<T> = use {
        val out = ArrayList<T>(count)
        while (moveToNext()) out += row(this)
        out
    }

    private fun Cursor.str(name: String): String? = getColumnIndexOrThrow(name).let { if (isNull(it)) null else getString(it) }
    private fun Cursor.long(name: String): Long = getLong(getColumnIndexOrThrow(name))
    private fun Cursor.longOrNull(name: String): Long? = getColumnIndexOrThrow(name).let { if (isNull(it)) null else getLong(it) }
    private fun Cursor.int(name: String): Int = getInt(getColumnIndexOrThrow(name))
    private fun Cursor.intOrNull(name: String): Int? = getColumnIndexOrThrow(name).let { if (isNull(it)) null else getInt(it) }

    private fun query(sql: String, vararg args: Any?): Cursor =
        readableDatabase.rawQuery(sql, args.map { it?.toString() }.toTypedArray())

    private fun scalarLong(sql: String, vararg args: Any?): Long? =
        query(sql, *args).use { if (it.moveToFirst() && !it.isNull(0)) it.getLong(0) else null }

    private fun exec(sql: String, vararg args: Any?): Int {
        val stmt = writableDatabase.compileStatement(sql)
        args.forEachIndexed { i, a ->
            when (a) {
                null -> stmt.bindNull(i + 1)
                is Long -> stmt.bindLong(i + 1, a)
                is Int -> stmt.bindLong(i + 1, a.toLong())
                is Boolean -> stmt.bindLong(i + 1, if (a) 1 else 0)
                else -> stmt.bindString(i + 1, a.toString())
            }
        }
        return stmt.use { it.executeUpdateDelete() }
    }

    private fun placeholders(n: Int) = List(n) { "?" }.joinToString(",")

    // ------------------------------------------------------------- sources

    fun addSource(kind: String, value: String, seeded: Boolean = true): Source {
        val (k, v) = normalize(kind, value)
        if (findSource(k, v) != null) throw IllegalStateException("${Kinds.LABELS[k]} '$v' is already followed.")
        val id = writableDatabase.insertOrThrow("sources", null, ContentValues().apply {
            put("kind", k); put("value", v); put("added_at", now()); put("seeded", if (seeded) 1 else 0)
        })
        return Source(k, v, id)
    }

    fun removeSource(id: Long) = exec("DELETE FROM sources WHERE id=?", id) > 0

    private fun sourceFrom(c: Cursor) = Source(c.str("kind")!!, c.str("value")!!, c.long("id"), c.str("topic"))

    fun sources(): List<Source> =
        query("SELECT id, kind, value, topic FROM sources WHERE active=1 ORDER BY kind, value").all(::sourceFrom)

    fun sourceById(id: Long): Source? =
        query("SELECT id, kind, value, topic FROM sources WHERE id=?", id).all(::sourceFrom).firstOrNull()

    fun findSource(kind: String, value: String): Source? =
        query("SELECT id, kind, value, topic FROM sources WHERE kind=? AND value=?", kind, value).all(::sourceFrom).firstOrNull()

    fun sourceCounts(): List<SourceRow> = query(
        """SELECT s.id, s.kind, s.value, s.topic, s.last_checked, s.failures, s.last_error,
                  SUM(CASE WHEN p.read=0 AND p.hidden=0 THEN 1 ELSE 0 END) AS unread,
                  SUM(CASE WHEN p.guid IS NOT NULL AND p.hidden=0 THEN 1 ELSE 0 END) AS total
           FROM sources s LEFT JOIN posts p ON p.source_id = s.id
           WHERE s.active=1 GROUP BY s.id ORDER BY s.kind, s.value"""
    ).all {
        SourceRow(it.long("id"), it.str("kind")!!, it.str("value")!!, it.str("topic"), it.str("last_checked"),
            it.int("failures"), it.str("last_error"), it.int("unread"), it.int("total"))
    }

    fun recordOutcome(id: Long, error: String?) {
        if (error == null) exec("UPDATE sources SET failures=0, last_error=NULL, last_checked=? WHERE id=?", now(), id)
        else exec("UPDATE sources SET failures=failures+1, last_error=?, last_checked=? WHERE id=?", error.take(300), now(), id)
    }

    fun unseededIds(): Set<Long> = query("SELECT id FROM sources WHERE seeded=0").all { it.getLong(0) }.toSet()
    fun markSeeded(id: Long) { exec("UPDATE sources SET seeded=1 WHERE id=?", id) }

    fun setSourceTopic(id: Long, topic: String?): Boolean {
        val t = topic?.trim()?.split(Regex("\\s+"))?.joinToString(" ")?.lowercase()?.take(40)?.ifEmpty { null }
        return exec("UPDATE sources SET topic=? WHERE id=?", t, id) > 0
    }

    fun topics(): List<String> =
        query("SELECT DISTINCT topic FROM sources WHERE active=1 AND topic IS NOT NULL ORDER BY topic").all { it.getString(0) }

    fun sourceIdsForTopic(topic: String): Set<Long> =
        query("SELECT id FROM sources WHERE active=1 AND topic=?", topic).all { it.getLong(0) }.toSet()

    // --------------------------------------------------------------- posts

    /** Insert unseen posts; returns the genuinely new ones. markSeen = recorded as read. */
    fun ingest(posts: List<Post>, markSeen: Boolean = false): List<Post> {
        if (posts.isEmpty()) return emptyList()
        val db = writableDatabase
        val fresh = mutableListOf<Post>()
        val now = now()
        db.beginTransaction()
        try {
            for (p in posts) {
                val id = db.insertWithOnConflict("posts", null, ContentValues().apply {
                    put("guid", p.guid); put("title", p.title); put("url", p.url)
                    put("author", p.author); put("published", p.published)
                    if (p.sourceId != null) put("source_id", p.sourceId) else putNull("source_id")
                    put("first_seen", now)
                    put("read", if (markSeen) 1 else 0)
                    put("notified", if (markSeen) 1 else 0)
                    put("summary", p.summary); put("content", p.content); put("image", p.image)
                }, SQLiteDatabase.CONFLICT_IGNORE)
                if (id != -1L) fresh += p
                else if (p.summary != null || p.content != null || p.image != null) {
                    exec("""UPDATE posts SET summary=COALESCE(summary,?), content=COALESCE(content,?), image=COALESCE(image,?)
                            WHERE guid=? AND (summary IS NULL OR content IS NULL OR image IS NULL)""",
                        p.summary, p.content, p.image, p.guid)
                }
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
        return fresh
    }

    private val postColumns = """p.rowid AS id, p.guid, p.title, p.url, p.author, p.published, p.read, p.starred,
        p.hidden, p.summary, p.image, p.note, p.content IS NOT NULL AS has_content, LENGTH(p.content) AS body_chars,
        s.id AS source_id, s.kind AS source_kind, s.value AS source_value, s.topic AS topic"""

    private fun postFrom(c: Cursor, withContent: Boolean = false) = PostRow(
        id = c.long("id"), guid = c.str("guid")!!, title = c.str("title")!!, url = c.str("url")!!,
        author = c.str("author"), published = c.str("published"),
        read = c.int("read") == 1, starred = c.int("starred") == 1, hidden = c.int("hidden") == 1,
        summary = c.str("summary"), image = c.str("image"), hasContent = c.int("has_content") == 1,
        bodyChars = c.intOrNull("body_chars"), sourceId = c.longOrNull("source_id"),
        sourceKind = c.str("source_kind"), sourceValue = c.str("source_value"), note = c.str("note"),
        content = if (withContent) c.str("content") else null, topic = c.str("topic"),
    )

    private fun escapeLike(t: String) = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    fun search(
        query: String = "", scope: Scope = Scope.UNREAD, sourceId: Long? = null, limit: Int = 300,
        filter: PostFilter = PostFilter(),
    ): List<PostRow> {
        val where = mutableListOf(if (scope == Scope.HIDDEN) "p.hidden=1" else "p.hidden=0")
        val args = mutableListOf<Any?>()
        when (scope) {
            Scope.UNREAD -> where += "p.read=0"
            Scope.STARRED -> where += "p.starred=1"
            else -> {}
        }
        if (sourceId != null) { where += "p.source_id=?"; args += sourceId }
        when (filter.topic) {
            null -> {}
            "" -> where += "s.topic IS NULL"
            else -> { where += "s.topic=?"; args += filter.topic }
        }
        when (filter.kind) {
            null -> {}
            "medium" -> where += "s.kind IN ('${Kinds.MEDIUM_USER}','${Kinds.MEDIUM_TAG}','${Kinds.MEDIUM_PUB}')"
            else -> { where += "s.kind=?"; args += filter.kind }
        }
        filter.period.days?.let {
            where += "COALESCE(p.published, p.first_seen) >= ?"
            args += Instant.now().minus(it, ChronoUnit.DAYS).toString()
        }
        if (filter.withImage) where += "p.image IS NOT NULL"
        val teaser = Html.TEASER_CHARS
        val quickMax = (7 * 230 * 6 / 0.65).toInt()
        when (filter.length) {
            Length.ANY -> {}
            Length.QUICK -> where += "(p.content IS NULL OR LENGTH(p.content) <= $quickMax)"
            Length.LONG -> where += "LENGTH(p.content) > $quickMax"
            Length.FULL -> where += "LENGTH(p.content) >= $teaser"
        }
        for (term in query.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }.take(8)) {
            where += "(p.title LIKE ? ESCAPE '\\' OR p.author LIKE ? ESCAPE '\\' OR s.value LIKE ? ESCAPE '\\' OR p.summary LIKE ? ESCAPE '\\')"
            val like = "%${escapeLike(term)}%"
            args.addAll(listOf(like, like, like, like))
        }
        val order = when {
            filter.sort == Sort.OLDEST -> "COALESCE(p.published, p.first_seen) ASC"
            filter.sort == Sort.SHORTEST -> "COALESCE(LENGTH(p.content), 0) ASC, COALESCE(p.published, p.first_seen) DESC"
            scope == Scope.STARRED -> "p.starred_at DESC"
            else -> "COALESCE(p.published, p.first_seen) DESC"
        }
        args += limit
        return query("""SELECT $postColumns FROM posts p LEFT JOIN sources s ON s.id = p.source_id
                        WHERE ${where.joinToString(" AND ")} ORDER BY $order LIMIT ?""", *args.toTypedArray())
            .all { postFrom(it) }
    }

    fun getPost(id: Long): PostRow? =
        query("SELECT $postColumns, p.content FROM posts p LEFT JOIN sources s ON s.id = p.source_id WHERE p.rowid=?", id)
            .all { postFrom(it, withContent = true) }.firstOrNull()

    fun markRead(guids: List<String>): Int {
        if (guids.isEmpty()) return 0
        return exec("UPDATE posts SET read=1, notified=1, read_at=COALESCE(read_at, ?) WHERE guid IN (${placeholders(guids.size)})",
            now(), *guids.toTypedArray())
    }

    fun markUnread(guids: List<String>): Int {
        if (guids.isEmpty()) return 0
        return exec("UPDATE posts SET read=0, read_at=NULL WHERE read=1 AND hidden=0 AND guid IN (${placeholders(guids.size)})",
            *guids.toTypedArray())
    }

    fun markAllRead(): Int = exec("UPDATE posts SET read=1, notified=1, read_at=? WHERE read=0 AND hidden=0", now())

    /** Read and never notified, without counting as you having read them. */
    fun markFiltered(guids: List<String>): Int {
        if (guids.isEmpty()) return 0
        return exec("UPDATE posts SET read=1, notified=1 WHERE guid IN (${placeholders(guids.size)})", *guids.toTypedArray())
    }

    fun hide(guids: List<String>): Int {
        if (guids.isEmpty()) return 0
        return exec("UPDATE posts SET hidden=1, read=1, notified=1 WHERE hidden=0 AND guid IN (${placeholders(guids.size)})",
            *guids.toTypedArray())
    }

    fun unhide(guids: List<String>): Int {
        if (guids.isEmpty()) return 0
        return exec("UPDATE posts SET hidden=0, read=0 WHERE hidden=1 AND guid IN (${placeholders(guids.size)})", *guids.toTypedArray())
    }

    /** Saving something is the opposite of wanting it gone: it also restores a removed post. */
    fun setStarred(guids: List<String>, starred: Boolean): Int {
        if (guids.isEmpty()) return 0
        val ph = placeholders(guids.size)
        return if (starred) exec("UPDATE posts SET starred=1, starred_at=?, hidden=0 WHERE starred=0 AND guid IN ($ph)", now(), *guids.toTypedArray())
        else exec("UPDATE posts SET starred=0, starred_at=NULL WHERE starred=1 AND guid IN ($ph)", *guids.toTypedArray())
    }

    fun randomUnread(): Long? = scalarLong("SELECT rowid FROM posts WHERE read=0 AND hidden=0 ORDER BY RANDOM() LIMIT 1")

    fun unnotified(limit: Int = 20): List<PostRow> = query(
        """SELECT $postColumns FROM posts p LEFT JOIN sources s ON s.id = p.source_id
           WHERE p.notified=0 AND p.read=0 AND p.hidden=0 ORDER BY COALESCE(p.published, p.first_seen) DESC LIMIT ?""", limit
    ).all { postFrom(it) }

    fun markNotified() { exec("UPDATE posts SET notified=1 WHERE notified=0") }

    fun stats(): Stats = query(
        """SELECT (SELECT COUNT(*) FROM sources WHERE active=1) AS sources,
                  COALESCE(SUM(hidden=0),0) AS posts, COALESCE(SUM(read=0 AND hidden=0),0) AS unread,
                  COALESCE(SUM(starred=1 AND hidden=0),0) AS starred, COALESCE(SUM(hidden=1),0) AS hidden FROM posts"""
    ).all { Stats(it.int("sources"), it.int("posts"), it.int("unread"), it.int("starred"), it.int("hidden")) }.first()

    /** Posts you read per local day, oldest first, zero-filled. */
    fun activity(days: Int = 14): List<Pair<LocalDate, Int>> {
        val zone = ZoneId.systemDefault()
        val today = LocalDate.now(zone)
        val start = today.minusDays((days - 1).toLong())
        val counts = mutableMapOf<LocalDate, Int>()
        query("SELECT read_at FROM posts WHERE read_at >= ?", start.atStartOfDay(zone).toInstant().toString()).all { it.getString(0) }
            .forEach { ts ->
                runCatching { Instant.parse(ts).atZone(zone).toLocalDate() }.getOrNull()?.let { counts.merge(it, 1, Int::plus) }
            }
        return (0 until days).map { start.plusDays(it.toLong()).let { d -> d to (counts[d] ?: 0) } }
    }

    /** Read and unread counts per topic; read = what you read in the last [days]. */
    fun topicStats(days: Int = 30): List<TopicStat> = query(
        """SELECT s.topic AS topic,
                  SUM(CASE WHEN p.read_at >= ? THEN 1 ELSE 0 END) AS read,
                  SUM(CASE WHEN p.read=0 AND p.hidden=0 THEN 1 ELSE 0 END) AS unread
           FROM posts p JOIN sources s ON s.id = p.source_id
           GROUP BY s.topic ORDER BY read DESC, unread DESC""",
        Instant.now().minus(days.toLong(), ChronoUnit.DAYS).toString()
    ).all { TopicStat(it.str("topic"), it.int("read"), it.int("unread")) }

    fun prune(keepDays: Int = 180): Int {
        val cutoff = Instant.now().minus(keepDays.toLong(), ChronoUnit.DAYS).toString()
        return exec("""DELETE FROM posts WHERE read=1 AND hidden=0 AND starred=0 AND note IS NULL AND first_seen < ?
                       AND guid NOT IN (SELECT guid FROM plan)""", cutoff)
    }

    /** Let old unread posts go. Saved posts and today's plan stay. */
    fun expireUnread(days: Int): Int {
        if (days <= 0) return 0
        val cutoff = Instant.now().minus(days.toLong(), ChronoUnit.DAYS).toString()
        return exec("""UPDATE posts SET read=1, notified=1
                       WHERE read=0 AND hidden=0 AND starred=0 AND COALESCE(published, first_seen) < ?
                         AND guid NOT IN (SELECT guid FROM plan WHERE day >= ?)""", cutoff, LocalDate.now().toString())
    }

    // --------------------------------------------------------------- rules

    fun addRule(action: String, pattern: String, sourceId: Long?): Long {
        val p = pattern.trim().split(Regex("\\s+")).joinToString(" ")
        require(action == "mute" || action == "require") { "A rule is either mute or require." }
        require(p.isNotEmpty() && p.length <= 200) { "A rule needs a word or phrase of up to 200 characters." }
        require(action != "require" || sourceId != null) { "\"Only show\" belongs to one source; pick it." }
        scalarLong("SELECT id FROM rules WHERE action=? AND pattern=? AND source_id IS ?", action, p, sourceId)?.let { return it }
        return writableDatabase.insertOrThrow("rules", null, ContentValues().apply {
            put("action", action); put("pattern", p); put("created_at", now())
            if (sourceId != null) put("source_id", sourceId) else putNull("source_id")
        })
    }

    fun removeRule(id: Long) = exec("DELETE FROM rules WHERE id=?", id) > 0

    fun rules(): List<Rule> = query(
        """SELECT r.id, r.action, r.pattern, r.source_id, s.value AS source_value
           FROM rules r LEFT JOIN sources s ON s.id = r.source_id ORDER BY r.action, s.value, r.pattern"""
    ).all { Rule(it.long("id"), it.str("action")!!, it.str("pattern")!!, it.longOrNull("source_id"), it.str("source_value")) }

    fun unreadForFiltering(): List<Post> = query(
        "SELECT guid, title, url, author, source_id, summary FROM posts WHERE read=0 AND hidden=0 AND starred=0"
    ).all { Post(it.str("guid")!!, it.str("title")!!, it.str("url")!!, it.str("author"), null, it.longOrNull("source_id"), it.str("summary")) }

    // ---------------------------------------------------------- daily plan

    fun planCandidates(limit: Int = 2000): List<Candidate> = query(
        """SELECT p.guid, p.source_id, p.starred, COALESCE(p.published, p.first_seen) AS published, LENGTH(p.content) AS body_chars
           FROM posts p JOIN sources s ON s.id = p.source_id
           WHERE p.read=0 AND p.hidden=0 AND s.active=1
           ORDER BY COALESCE(p.published, p.first_seen) DESC LIMIT ?""", limit
    ).all { Candidate(it.str("guid")!!, it.longOrNull("source_id"), it.int("starred") == 1, it.str("published"), it.intOrNull("body_chars")) }

    fun plannedGuids(sinceDay: String): Set<String> =
        query("SELECT guid FROM plan WHERE day >= ?", sinceDay).all { it.getString(0) }.toSet()

    fun savePlan(day: String, guids: List<String>, topic: String?, changedAt: Long? = null) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            exec("INSERT OR REPLACE INTO plan_days (day, changed_at) VALUES (?, COALESCE(?, $NOW_MS))", day, changedAt)
            exec("DELETE FROM plan WHERE day=?", day)
            guids.forEachIndexed { i, g -> exec("INSERT OR IGNORE INTO plan (day, guid, position, topic) VALUES (?,?,?,?)", day, g, i, topic) }
            db.setTransactionSuccessful()
        } finally { db.endTransaction() }
    }

    fun replaceInPlan(day: String, old: String, new: String): Boolean {
        exec("INSERT OR REPLACE INTO plan_days (day, changed_at) VALUES (?, $NOW_MS)", day)
        return exec("UPDATE plan SET guid=? WHERE day=? AND guid=?", new, day, old) > 0
    }

    fun planItems(day: String): List<PostRow> = query(
        """SELECT $postColumns FROM plan pl JOIN posts p ON p.guid = pl.guid
           LEFT JOIN sources s ON s.id = p.source_id
           WHERE pl.day=? AND p.hidden=0 ORDER BY pl.position""", day
    ).all { postFrom(it) }

    fun planTopic(day: String): String? = query("SELECT topic FROM plan WHERE day=? LIMIT 1", day).all { it.str("topic") }.firstOrNull()

    fun hasPlan(day: String) = scalarLong("SELECT 1 FROM plan WHERE day=? LIMIT 1", day) != null

    /** (day, total, done), newest first. */
    fun planDays(beforeOrOn: String): List<Triple<String, Int, Int>> = query(
        """SELECT pl.day, COUNT(*) AS total, SUM(p.read) AS done FROM plan pl JOIN posts p ON p.guid = pl.guid
           WHERE pl.day <= ? AND p.hidden=0 GROUP BY pl.day ORDER BY pl.day DESC LIMIT 400""", beforeOrOn
    ).all { Triple(it.getString(0), it.getInt(1), it.getInt(2)) }

    fun setNote(id: Long, note: String): Boolean {
        val n = note.trim().take(2000).ifEmpty { null }
        return exec("UPDATE posts SET note=?, note_at=? WHERE rowid=?", n, if (n != null) now() else null, id) > 0
    }

    fun notes(days: Int = 7): List<Note> = query(
        """SELECT p.rowid AS id, p.title, p.note, p.note_at, s.value AS source_value
           FROM posts p LEFT JOIN sources s ON s.id = p.source_id
           WHERE p.note IS NOT NULL AND p.note_at >= ? ORDER BY p.note_at DESC""",
        Instant.now().minus(days.toLong(), ChronoUnit.DAYS).toString()
    ).all { Note(it.long("id"), it.str("title")!!, it.str("note")!!, it.str("note_at")!!, it.str("source_value")) }

    // ---------------------------------------------------------------- meta

    fun getMeta(key: String): String? = query("SELECT value FROM meta WHERE key=?", key).all { it.getString(0) }.firstOrNull()

    fun setMeta(key: String, value: String) {
        // INSERT OR REPLACE, not an upsert: ON CONFLICT DO UPDATE needs SQLite
        // 3.24, which Android only ships from API 30.
        exec("INSERT OR REPLACE INTO meta (key, value) VALUES (?,?)", key, value)
    }
}
