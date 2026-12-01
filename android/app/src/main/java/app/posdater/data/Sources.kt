package app.posdater.data

import java.net.URI
import java.net.URLEncoder

/**
 * Feed sources. Medium, YouTube and a plain blog are all RSS/Atom behind
 * different URL shapes, so a source is just a kind plus a value that together
 * resolve to a feed URL. Port of posdater/sources.py.
 */
object Kinds {
    const val MEDIUM_USER = "medium_user"
    const val MEDIUM_TAG = "medium_tag"
    const val MEDIUM_PUB = "medium_publication"
    const val YOUTUBE = "youtube"
    const val RSS = "rss"

    val LABELS = linkedMapOf(
        MEDIUM_USER to "Medium account",
        MEDIUM_TAG to "Medium tag",
        MEDIUM_PUB to "Medium publication",
        YOUTUBE to "YouTube channel",
        RSS to "Blog / RSS feed",
    )
    val HINTS = mapOf(
        MEDIUM_USER to "@handle",
        MEDIUM_TAG to "tag, e.g. bug-bounty",
        MEDIUM_PUB to "publication slug",
        YOUTUBE to "channel URL or @handle",
        RSS to "site or feed URL",
    )
}

class InvalidSource(message: String) : IllegalArgumentException(message)

data class Source(val kind: String, val value: String, val id: Long = 0, val topic: String? = null) {
    val feedUrl: String get() = feedUrl(kind, value)
    val display: String get() = prettySource(kind, value)
}

private val HANDLE_RE = Regex("^@[A-Za-z0-9._-]{1,64}$")
private val TAG_RE = Regex("^[A-Za-z0-9][A-Za-z0-9-]{0,64}$")
private val YT_CHANNEL_RE = Regex("^UC[A-Za-z0-9_-]{22}$")
private val YT_PAGE_RE = Regex(
    "^(?:https?://)?(?:www\\.|m\\.)?youtube\\.com/(@[A-Za-z0-9._-]{1,100}|c/[A-Za-z0-9._-]{1,100}|user/[A-Za-z0-9._-]{1,100})/?(?:[?#].*)?$"
)

/** Validate and canonicalise. The single choke point keeping input out of URL structure. */
fun normalize(kind: String, value: String): Pair<String, String> {
    val k = kind.trim().lowercase()
    var v = value.trim()
    if (v.isEmpty()) throw InvalidSource("Value cannot be empty.")
    return when (k) {
        Kinds.MEDIUM_USER -> {
            v = Regex("^https?://(www\\.)?medium\\.com/").replace(v, "").trimEnd('/')
            if (!v.startsWith("@")) v = "@$v"
            if (!HANDLE_RE.matches(v)) throw InvalidSource("'$v' is not a Medium handle (@name).")
            k to v.lowercase()
        }
        Kinds.MEDIUM_TAG -> {
            v = Regex("^https?://(www\\.)?medium\\.com/tag/").replace(v, "").trimEnd('/')
            v = v.lowercase().replace(" ", "-")
            if (!TAG_RE.matches(v)) throw InvalidSource("'$v' is not a valid Medium tag.")
            k to v
        }
        Kinds.MEDIUM_PUB -> {
            v = v.lowercase().trim('/')
            if (!TAG_RE.matches(v)) throw InvalidSource("'$v' is not a valid Medium publication slug.")
            k to v
        }
        Kinds.YOUTUBE -> {
            if (YT_CHANNEL_RE.matches(v)) return k to v
            Regex("/channel/(UC[A-Za-z0-9_-]{22})").find(v)?.let { return k to it.groupValues[1] }
            throw InvalidSource("Expected a YouTube channel id (UC…), a /channel/ URL, or a channel page like youtube.com/@name.")
        }
        Kinds.RSS -> {
            if (!v.startsWith("http://") && !v.startsWith("https://")) v = "https://$v"
            val uri = try { URI(v) } catch (e: Exception) { throw InvalidSource("'$v' is not a URL.") }
            if (uri.scheme !in setOf("http", "https") || uri.host.isNullOrEmpty()) {
                throw InvalidSource("'$v' is not an http(s) URL.")
            }
            k to v
        }
        else -> throw InvalidSource("Unknown source kind '$kind'.")
    }
}

private fun enc(s: String) = URLEncoder.encode(s, "UTF-8")

fun feedUrl(kind: String, value: String): String = when (kind) {
    Kinds.MEDIUM_USER -> "https://medium.com/feed/" + "@" + enc(value.removePrefix("@"))
    Kinds.MEDIUM_TAG -> "https://medium.com/feed/tag/" + enc(value)
    Kinds.MEDIUM_PUB -> "https://medium.com/feed/" + enc(value)
    Kinds.YOUTUBE -> "https://www.youtube.com/feeds/videos.xml?channel_id=" + enc(value)
    Kinds.RSS -> value
    else -> throw InvalidSource("Unknown source kind '$kind'.")
}

/** Guess the kind from the value alone, or null when ambiguous. */
fun inferKind(value: String): String? {
    val v = value.trim()
    if (v.isEmpty()) return null
    if (v.startsWith("@")) return Kinds.MEDIUM_USER
    if (YT_CHANNEL_RE.matches(v) || "youtube.com/channel/" in v || YT_PAGE_RE.matches(v)) return Kinds.YOUTUBE
    if (Regex("^https?://(www\\.)?medium\\.com/tag/").containsMatchIn(v)) return Kinds.MEDIUM_TAG
    if (Regex("^https?://(www\\.)?medium\\.com/@").containsMatchIn(v)) return Kinds.MEDIUM_USER
    if (v.startsWith("http://") || v.startsWith("https://")) return Kinds.RSS
    return null
}

/** The channel page to read the UC… id from, for a value that does not contain it. */
fun youtubePageUrl(value: String): String? {
    val v = value.trim()
    if (YT_CHANNEL_RE.matches(v) || "/channel/" in v) return null
    if (Regex("^@[A-Za-z0-9._-]{1,100}$").matches(v)) return "https://www.youtube.com/$v"
    return YT_PAGE_RE.find(v)?.let { "https://www.youtube.com/${it.groupValues[1]}" }
}

/** Map a feed URL (from OPML) back to the most specific kind. */
fun fromFeedUrl(url: String): Pair<String, String> {
    val u = url.trim()
    val uri = try { URI(u) } catch (e: Exception) { throw InvalidSource("'$u' is not a URL.") }
    val host = (uri.host ?: "").lowercase()
    val path = (uri.path ?: "").trimEnd('/')
    if ((host == "medium.com" || host == "www.medium.com") && path.startsWith("/feed/")) {
        val rest = path.removePrefix("/feed/")
        if (rest.startsWith("tag/")) return normalize(Kinds.MEDIUM_TAG, rest.removePrefix("tag/"))
        if (rest.startsWith("@")) return normalize(Kinds.MEDIUM_USER, rest)
        if (rest.isNotEmpty() && "/" !in rest) return normalize(Kinds.MEDIUM_PUB, rest)
    }
    if (host.endsWith("youtube.com") && path == "/feeds/videos.xml") {
        Regex("channel_id=(UC[A-Za-z0-9_-]{22})").find(uri.rawQuery ?: "")?.let {
            return Kinds.YOUTUBE to it.groupValues[1]
        }
    }
    return normalize(Kinds.RSS, u)
}

/** "https://github.com/x/y/releases.atom" -> "github.com/x/y". */
fun prettySource(kind: String?, value: String?): String {
    if (value == null) return ""
    if (kind != Kinds.RSS) return value
    return value.replace(Regex("^https?://(www\\.)?", RegexOption.IGNORE_CASE), "")
        .replace(Regex("/(feed|rss|atom)(\\.xml)?/?$|/(releases|tags|commits)\\.atom$|/(index|feed|rss|atom)\\.xml$|/$",
            RegexOption.IGNORE_CASE), "")
}
