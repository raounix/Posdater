package app.posdater.data

import android.content.ContentValues
import android.database.sqlite.SQLiteDatabase
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.time.Instant
import java.time.LocalDate
import java.time.temporal.ChronoUnit
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

data class DesktopConfig(val address: String, val code: String) {
    val baseUrl: String get() = (if ("://" in address) address else "http://$address").trimEnd('/')
}

data class DesktopSyncResult(val sent: Int, val received: Int, val applied: Int)

/**
 * Two-way sync with Posdater on the desktop, over the local network. The
 * client half of posdater/sync.py -- see there for the protocol and the merge
 * rules, which this mirrors:
 *
 * - read is sticky (read on either side = read on both);
 * - starred, hidden, note, topic, plan, plan settings: newer wins;
 *   between two automatic plans of the same day, the desktop's is kept;
 * - unfollows and removed filters travel as tombstones.
 *
 * Requests are signed with HMAC-SHA256 over "time\nbody" using the pairing
 * code, so the code itself never crosses the network.
 */
object DesktopSync {
    private const val KEY_ADDRESS = "desktop_address"
    private const val KEY_CODE = "desktop_code"
    private const val KEY_CURSOR = "desktop_cursor"
    private const val KEY_PUSHED = "desktop_pushed"
    private const val KEY_LAST = "desktop_last_sync"
    private const val KEY_LAST_ERROR = "desktop_last_error"
    private const val KEY_PROTO = "desktop_protocol"
    /**
     * Bumped when what a sync sends changes. A phone on an older value sends
     * (and asks for) everything once -- harmless, applying a change twice is
     * a no-op. Version 2 fixed the first release never sending anything up.
     */
    private const val PROTOCOL = "2"
    private val WEEKDAYS = listOf("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

    // Note: rawQuery binds every argument as TEXT, and in SQLite any number
    // sorts below any text -- `changed_at > '0'` is never true. Every
    // numeric comparison below therefore casts its argument.
    private val lock = Mutex()
    private val store get() = Repo.store
    private val db: SQLiteDatabase get() = store.writableDatabase

    fun config(): DesktopConfig? {
        val a = store.getMeta(KEY_ADDRESS)?.ifBlank { null } ?: return null
        val c = store.getMeta(KEY_CODE)?.ifBlank { null } ?: return null
        return DesktopConfig(a, c)
    }

    fun lastSync(): String? = store.getMeta(KEY_LAST)?.ifBlank { null }
    fun lastError(): String? = store.getMeta(KEY_LAST_ERROR)?.ifBlank { null }

    fun forget() {
        listOf(KEY_ADDRESS, KEY_CODE, KEY_CURSOR, KEY_PUSHED, KEY_LAST, KEY_LAST_ERROR).forEach { store.setMeta(it, "") }
    }

    /** Base32 has no 0, 1 or 8; someone typing the code will read them in. */
    fun normaliseCode(code: String) = code.uppercase().filter { it.isLetterOrDigit() }
        .map { when (it) { '0' -> 'O'; '1' -> 'I'; '8' -> 'B'; else -> it } }.joinToString("")

    private fun sign(code: String, time: String, body: ByteArray): String {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(normaliseCode(code).toByteArray(), "HmacSHA256"))
        mac.update("$time\n".toByteArray())
        return mac.doFinal(body).joinToString("") { "%02x".format(it) }
    }

    private fun request(cfg: DesktopConfig, method: String, path: String, body: ByteArray, timeoutMs: Int): ByteArray {
        val conn = URL(cfg.baseUrl + path).openConnection() as HttpURLConnection
        try {
            val time = System.currentTimeMillis().toString()
            conn.requestMethod = method
            conn.connectTimeout = 6000
            conn.readTimeout = timeoutMs
            conn.setRequestProperty("X-Posdater-Time", time)
            conn.setRequestProperty("X-Posdater-Signature", sign(cfg.code, time, body))
            conn.setRequestProperty("Content-Type", "application/json")
            if (method == "POST") {
                conn.doOutput = true
                conn.setFixedLengthStreamingMode(body.size)
                conn.outputStream.use { it.write(body) }
            }
            val status = conn.responseCode
            val stream = if (status in 200..299) conn.inputStream else conn.errorStream
            val bytes = stream?.use { it.readBytes() } ?: ByteArray(0)
            if (status !in 200..299) {
                val detail = runCatching { JSONObject(String(bytes)).optString("detail") }.getOrNull()
                throw IOException(when (status) {
                    401 -> "Desktop refused: ${detail ?: "wrong pairing code"}"
                    403 -> "Desktop refused the connection (is it an older Posdater?)"
                    else -> "Desktop answered HTTP $status${detail?.let { ": $it" } ?: ""}"
                })
            }
            return bytes
        } finally {
            conn.disconnect()
        }
    }

    /** Check the address and code, and save them if they work. */
    suspend fun pair(address: String, code: String): String = withContext(Dispatchers.IO) {
        val cfg = DesktopConfig(address.trim(), code.trim())
        val reply = JSONObject(String(request(cfg, "GET", "/api/sync/ping", ByteArray(0), 8000)))
        if (!reply.optBoolean("ok")) throw IOException("That address is not a Posdater desktop.")
        val changed = config()?.let { it.address != cfg.address || normaliseCode(it.code) != normaliseCode(cfg.code) } ?: true
        store.setMeta(KEY_ADDRESS, cfg.address)
        store.setMeta(KEY_CODE, cfg.code)
        if (changed) { store.setMeta(KEY_CURSOR, "0"); store.setMeta(KEY_PUSHED, "0") }
        "Connected — the desktop follows ${reply.optInt("sources")} sources."
    }

    /** One full two-way sync. Throws IOException when the desktop is not reachable. */
    suspend fun sync(): DesktopSyncResult = lock.withLock {
        withContext(Dispatchers.IO) {
            val cfg = config() ?: throw IOException("Not paired with a desktop.")
            if (store.getMeta(KEY_PROTO) != PROTOCOL) {
                store.setMeta(KEY_PUSHED, "0")
                store.setMeta(KEY_CURSOR, "0")
            }
            val startedAt = System.currentTimeMillis()
            val pushedSince = store.getMeta(KEY_PUSHED)?.toLongOrNull() ?: 0L
            val payload = collect(pushedSince)
            payload.put("since", store.getMeta(KEY_CURSOR)?.toLongOrNull() ?: 0L)
            val sent = listOf("sources", "rules", "posts", "plans").sumOf { payload.optJSONArray(it)?.length() ?: 0 }
            try {
                val reply = JSONObject(String(request(cfg, "POST", "/api/sync/v1", payload.toString().toByteArray(), 120_000)))
                val (received, applied) = apply(reply)
                store.setMeta(KEY_CURSOR, reply.optLong("cursor").toString())
                // A little overlap, for the same reason as the desktop's cursor.
                store.setMeta(KEY_PUSHED, (startedAt - 2000).toString())
                store.setMeta(KEY_LAST, Instant.now().truncatedTo(ChronoUnit.SECONDS).toString())
                store.setMeta(KEY_LAST_ERROR, "")
                store.setMeta(KEY_PROTO, PROTOCOL)
                DesktopSyncResult(sent, received, applied)
            } catch (e: Exception) {
                store.setMeta(KEY_LAST_ERROR, e.message ?: e.javaClass.simpleName)
                throw e
            }
        }
    }

    // ------------------------------------------------------------ collect

    private fun srcKey(kind: String?, value: String?) = if (kind != null && value != null) "$kind:$value" else null

    private fun collect(since: Long): JSONObject {
        val out = JSONObject()
        val sources = JSONArray()
        db.rawQuery("SELECT kind, value, topic, changed_at FROM sources WHERE active=1 AND COALESCE(changed_at,0) > CAST(? AS INTEGER)",
            arrayOf(since.toString())).use { c ->
            while (c.moveToNext()) sources.put(JSONObject().put("kind", c.getString(0)).put("value", c.getString(1))
                .put("topic", if (c.isNull(2)) JSONObject.NULL else c.getString(2)).put("removed", false).put("changed", c.getLong(3)))
        }
        val rules = JSONArray()
        db.rawQuery("SELECT kind, key, changed_at FROM tombstones WHERE changed_at > CAST(? AS INTEGER)", arrayOf(since.toString())).use { c ->
            while (c.moveToNext()) {
                val key = c.getString(1)
                if (c.getString(0) == "source") {
                    sources.put(JSONObject().put("kind", key.substringBefore(':')).put("value", key.substringAfter(':'))
                        .put("removed", true).put("changed", c.getLong(2)))
                } else {
                    val parts = key.split("|", limit = 3)
                    if (parts.size == 3 && parts[2] != "?") rules.put(JSONObject().put("action", parts[0]).put("pattern", parts[1])
                        .put("source", parts[2].ifEmpty { null } ?: JSONObject.NULL).put("removed", true).put("changed", c.getLong(2)))
                }
            }
        }
        db.rawQuery("""SELECT r.action, r.pattern, r.changed_at, s.kind, s.value FROM rules r
                       LEFT JOIN sources s ON s.id = r.source_id WHERE COALESCE(r.changed_at,0) > CAST(? AS INTEGER)""", arrayOf(since.toString())).use { c ->
            while (c.moveToNext()) rules.put(JSONObject().put("action", c.getString(0)).put("pattern", c.getString(1))
                .put("source", srcKey(c.getString(3), c.getString(4)) ?: JSONObject.NULL).put("removed", false).put("changed", c.getLong(2)))
        }
        val plans = JSONArray()
        val planGuids = mutableSetOf<String>()
        db.rawQuery("SELECT day, changed_at FROM plan_days WHERE changed_at > CAST(? AS INTEGER) ORDER BY day DESC LIMIT 14", arrayOf(since.toString())).use { c ->
            while (c.moveToNext()) {
                val day = c.getString(0)
                val guids = mutableListOf<String>()
                var topic: String? = null
                db.rawQuery("SELECT guid, topic FROM plan WHERE day=? ORDER BY position", arrayOf(day)).use { p ->
                    while (p.moveToNext()) { guids += p.getString(0); if (!p.isNull(1)) topic = p.getString(1) }
                }
                if (guids.isEmpty()) continue
                planGuids += guids
                plans.put(JSONObject().put("day", day).put("guids", JSONArray(guids)).put("topic", topic ?: JSONObject.NULL)
                    .put("changed", c.getLong(1)))
            }
        }
        val posts = JSONArray()
        val seen = mutableSetOf<String>()
        val postSql = """SELECT p.guid, p.title, p.url, p.author, p.published, p.summary, p.image, p.read, p.starred,
                                p.hidden, p.note, p.changed_at, s.kind, s.value, p.read_at
                         FROM posts p LEFT JOIN sources s ON s.id = p.source_id"""
        fun addPost(c: android.database.Cursor) {
            seen += c.getString(0)
            posts.put(JSONObject().put("guid", c.getString(0)).put("title", c.getString(1)).put("url", c.getString(2))
                .put("author", c.getString(3) ?: JSONObject.NULL).put("published", c.getString(4) ?: JSONObject.NULL)
                .put("summary", c.getString(5) ?: JSONObject.NULL).put("image", c.getString(6) ?: JSONObject.NULL)
                .put("read", c.getInt(7) == 1).put("starred", c.getInt(8) == 1).put("hidden", c.getInt(9) == 1)
                .put("note", c.getString(10) ?: JSONObject.NULL).put("changed", if (c.isNull(11)) 0 else c.getLong(11))
                .put("source", srcKey(c.getString(12), c.getString(13)) ?: JSONObject.NULL)
                .put("read_at", c.getString(14) ?: JSONObject.NULL))
        }
        db.rawQuery("$postSql WHERE COALESCE(p.changed_at,0) > CAST(? AS INTEGER) ORDER BY p.changed_at DESC LIMIT 20000", arrayOf(since.toString())).use { c ->
            while (c.moveToNext()) addPost(c)
        }
        for (g in planGuids - seen) db.rawQuery("$postSql WHERE p.guid=?", arrayOf(g)).use { c -> if (c.moveToFirst()) addPost(c) }

        out.put("sources", sources).put("rules", rules).put("posts", posts).put("plans", plans)
        val settingsChanged = store.getMeta("plan_settings_changed")?.toLongOrNull() ?: 0L
        if (settingsChanged > since) {
            val s = Repo.planSettings()
            val schedule = JSONObject()
            s.schedule.forEach { (dow, topic) -> schedule.put(WEEKDAYS[dow - 1], topic) }
            out.put("settings", JSONObject().put("changed", settingsChanged).put("plan", JSONObject()
                .put("size", s.size).put("max_minutes", s.maxMinutes).put("expire_days", s.expireDays).put("schedule", schedule)))
        }
        return out
    }

    // -------------------------------------------------------------- apply

    private fun str(o: JSONObject, k: String): String? = if (o.isNull(k)) null else o.optString(k).ifEmpty { null }
    private fun parseSource(key: String?): Pair<String, String>? {
        if (key == null || ':' !in key) return null
        return runCatching { normalize(key.substringBefore(':'), key.substringAfter(':')) }.getOrNull()
    }
    private fun sourceId(kind: String, value: String): Long? =
        db.rawQuery("SELECT id FROM sources WHERE kind=? AND value=?", arrayOf(kind, value)).use { if (it.moveToFirst()) it.getLong(0) else null }
    private fun tombstone(kind: String, key: String): Long? =
        db.rawQuery("SELECT changed_at FROM tombstones WHERE kind=? AND key=?", arrayOf(kind, key)).use { if (it.moveToFirst()) it.getLong(0) else null }

    /** Returns (items received, items that changed something here). */
    private fun apply(reply: JSONObject): Pair<Int, Int> {
        var received = 0
        var applied = 0
        val now = Instant.now().truncatedTo(ChronoUnit.SECONDS).toString()
        db.beginTransaction()
        try {
            reply.optJSONArray("sources")?.let { arr ->
                for (i in 0 until arr.length()) {
                    received++
                    val o = arr.getJSONObject(i)
                    val (kind, value) = parseSource("${o.optString("kind")}:${o.optString("value")}") ?: continue
                    val changed = o.optLong("changed")
                    val key = "$kind:$value"
                    val row = db.rawQuery("SELECT id, topic, changed_at FROM sources WHERE kind=? AND value=?", arrayOf(kind, value))
                        .use { if (it.moveToFirst()) Triple(it.getLong(0), if (it.isNull(1)) null else it.getString(1), it.getLong(2)) else null }
                    if (o.optBoolean("removed")) {
                        if (row != null && row.third <= changed) {
                            db.execSQL("DELETE FROM sources WHERE id=?", arrayOf(row.first))
                            db.execSQL("UPDATE tombstones SET changed_at=? WHERE kind='source' AND key=?", arrayOf(changed, key))
                            applied++
                        }
                        continue
                    }
                    val topic = str(o, "topic")?.trim()?.lowercase()?.take(40)
                    if (row == null) {
                        if ((tombstone("source", key) ?: -1) >= changed) continue
                        db.insert("sources", null, ContentValues().apply {
                            put("kind", kind); put("value", value); put("added_at", now); put("seeded", 0)
                            put("topic", topic); put("changed_at", changed)
                        })
                        applied++
                    } else if (changed > row.third && topic != row.second) {
                        db.execSQL("UPDATE sources SET topic=?, changed_at=? WHERE id=?", arrayOf(topic, changed, row.first))
                        applied++
                    }
                }
            }
            reply.optJSONArray("rules")?.let { arr ->
                for (i in 0 until arr.length()) {
                    received++
                    val o = arr.getJSONObject(i)
                    val action = o.optString("action")
                    val pattern = o.optString("pattern").trim().split(Regex("\\s+")).joinToString(" ")
                    if (action !in setOf("mute", "require") || pattern.isEmpty() || pattern.length > 200) continue
                    val source = str(o, "source")
                    val sid = if (source != null) (parseSource(source)?.let { sourceId(it.first, it.second) } ?: continue) else null
                    val changed = o.optLong("changed")
                    val key = "$action|$pattern|${source ?: ""}"
                    // rawQuery cannot bind null, so a global rule gets its own query.
                    val existing = (if (sid == null)
                        db.rawQuery("SELECT id, changed_at FROM rules WHERE action=? AND pattern=? AND source_id IS NULL", arrayOf(action, pattern))
                    else
                        db.rawQuery("SELECT id, changed_at FROM rules WHERE action=? AND pattern=? AND source_id=?", arrayOf(action, pattern, sid.toString()))
                    ).use { if (it.moveToFirst()) it.getLong(0) to (if (it.isNull(1)) 0L else it.getLong(1)) else null }
                    if (o.optBoolean("removed")) {
                        if (existing != null && existing.second <= changed) {
                            db.execSQL("DELETE FROM rules WHERE id=?", arrayOf(existing.first))
                            db.execSQL("UPDATE tombstones SET changed_at=? WHERE kind='rule' AND key=?", arrayOf(changed, key))
                            applied++
                        }
                        continue
                    }
                    if (existing != null || (tombstone("rule", key) ?: -1) >= changed) continue
                    db.insert("rules", null, ContentValues().apply {
                        put("action", action); put("pattern", pattern); put("created_at", now); put("changed_at", changed)
                        if (sid != null) put("source_id", sid) else putNull("source_id")
                    })
                    db.execSQL("DELETE FROM tombstones WHERE kind='rule' AND key=?", arrayOf(key))
                    applied++
                }
            }
            reply.optJSONArray("posts")?.let { arr ->
                for (i in 0 until arr.length()) {
                    received++
                    if (applyPost(arr.getJSONObject(i), now)) applied++
                }
            }
            reply.optJSONArray("plans")?.let { arr ->
                for (i in 0 until arr.length()) {
                    received++
                    val o = arr.getJSONObject(i)
                    val day = o.optString("day")
                    if (runCatching { LocalDate.parse(day) }.isFailure) continue
                    val changed = o.optLong("changed")
                    val local = db.rawQuery("SELECT changed_at FROM plan_days WHERE day=?", arrayOf(day)).use { if (it.moveToFirst()) it.getLong(0) else null }
                    if (local != null && local > changed) continue // ties go to the desktop
                    val guids = o.optJSONArray("guids") ?: continue
                    val present = (0 until minOf(guids.length(), 20)).map { guids.getString(it) }.filter { g ->
                        db.rawQuery("SELECT 1 FROM posts WHERE guid=?", arrayOf(g)).use { it.moveToFirst() }
                    }
                    if (present.isEmpty()) continue
                    db.execSQL("INSERT OR REPLACE INTO plan_days (day, changed_at) VALUES (?,?)", arrayOf(day, changed))
                    db.execSQL("DELETE FROM plan WHERE day=?", arrayOf(day))
                    present.forEachIndexed { pos, g ->
                        db.execSQL("INSERT OR IGNORE INTO plan (day, guid, position, topic) VALUES (?,?,?,?)", arrayOf(day, g, pos, str(o, "topic")))
                    }
                    applied++
                }
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
        reply.optJSONObject("settings")?.let { o ->
            received++
            val changed = o.optLong("changed")
            if (changed > (store.getMeta("plan_settings_changed")?.toLongOrNull() ?: 0L)) {
                val p = o.optJSONObject("plan") ?: return@let
                val sched = p.optJSONObject("schedule")
                val schedule = buildMap {
                    WEEKDAYS.forEachIndexed { i, name -> sched?.optString(name)?.ifBlank { null }?.let { put(i + 1, it) } }
                }
                val cur = Repo.planSettings()
                Repo.savePlanSettings(cur.copy(
                    size = p.optInt("size", cur.size).coerceIn(1, 10),
                    maxMinutes = p.optInt("max_minutes", cur.maxMinutes).coerceIn(3, 120),
                    expireDays = p.optInt("expire_days", cur.expireDays).coerceIn(0, 365),
                    schedule = schedule,
                ), changedAt = changed)
                applied++
            }
        }
        return received to applied
    }

    private fun applyPost(o: JSONObject, now: String): Boolean {
        val guid = str(o, "guid") ?: return false
        val read = o.optBoolean("read"); val starred = o.optBoolean("starred"); val hidden = o.optBoolean("hidden")
        val note = str(o, "note")?.trim()?.take(2000)
        val changed = o.optLong("changed")
        // When it was read *there*, or null if it was only marked seen. Never
        // "now": that would count a week of desktop reading as today's.
        val readAt = str(o, "read_at")?.let { runCatching { Instant.parse(it.replace("+00:00", "Z")).truncatedTo(ChronoUnit.SECONDS).toString() }.getOrNull() }
        data class Local(val id: Long, val read: Int, val starred: Int, val hidden: Int, val note: String?, val changed: Long)
        val row = db.rawQuery("SELECT rowid, read, starred, hidden, note, changed_at FROM posts WHERE guid=?", arrayOf(guid)).use {
            if (it.moveToFirst()) Local(it.getLong(0), it.getInt(1), it.getInt(2), it.getInt(3),
                if (it.isNull(4)) null else it.getString(4), if (it.isNull(5)) 0 else it.getLong(5)) else null
        }
        if (row == null) {
            if (read && !starred && !hidden && note == null) return false // a read post you never saw: not worth storing
            val title = str(o, "title") ?: return false
            val url = FeedParser.safeUrl(str(o, "url")) ?: return false
            val sid = parseSource(str(o, "source"))?.let { sourceId(it.first, it.second) }
            db.insert("posts", null, ContentValues().apply {
                put("guid", guid); put("title", title.take(500)); put("url", url)
                put("author", str(o, "author")); put("published", str(o, "published"))
                if (sid != null) put("source_id", sid) else putNull("source_id")
                put("first_seen", now); put("read", if (read || hidden) 1 else 0); put("hidden", if (hidden) 1 else 0)
                put("notified", 1) // already news on the desktop: no notification here
                put("summary", str(o, "summary")); put("image", FeedParser.safeUrl(str(o, "image")))
                put("starred", if (starred) 1 else 0); if (starred) put("starred_at", now)
                put("note", note); if (note != null) put("note_at", now)
                if (read && readAt != null) put("read_at", readAt)
                put("changed_at", changed)
            })
            return true
        }
        var newRead = if (row.read == 1 || read) 1 else 0
        val (newStarred, newHidden, newNote) = when {
            changed > row.changed -> Triple(if (starred) 1 else 0, if (hidden) 1 else 0, note)
            changed == row.changed -> Triple(if (row.starred == 1 || starred) 1 else 0, if (row.hidden == 1 || hidden) 1 else 0, row.note ?: note)
            else -> Triple(row.starred, row.hidden, row.note)
        }
        if (newHidden == 1) newRead = 1
        if (newRead == row.read && newStarred == row.starred && newHidden == row.hidden && newNote == row.note) return false
        db.execSQL(
            """UPDATE posts SET read=?, starred=?, hidden=?, note=?,
                   notified = CASE WHEN ?=1 THEN 1 ELSE notified END,
                   read_at = CASE WHEN ?=1 THEN COALESCE(read_at, ?) ELSE read_at END,
                   starred_at = CASE WHEN ?=1 THEN COALESCE(starred_at, ?) ELSE NULL END,
                   note_at = CASE WHEN ? IS NOT NULL THEN COALESCE(note_at, ?) ELSE NULL END,
                   changed_at = ?
               WHERE rowid=?""",
            arrayOf<Any?>(newRead, newStarred, newHidden, newNote, newRead, newRead, readAt, newStarred, now, newNote, now,
                maxOf(row.changed, changed), row.id))
        return true
    }
}
