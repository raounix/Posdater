package app.posdater.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.jsoup.Jsoup
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.util.concurrent.ConcurrentHashMap

class HostRateLimited(message: String) : Exception(message)

/**
 * HTTP for one fetch pass. Port of the throttling in posdater/feeds.py:
 *
 * - requests to one host are serialised and spaced out (Medium rate-limits
 *   per host, so parallel requests just earn parallel 429s);
 * - 429 and 5xx are retried with backoff, honouring Retry-After;
 * - once a host has throttled three feeds in a row, the rest of its feeds are
 *   skipped for this pass instead of each burning its own retries.
 */
class Fetcher(private val hostIntervalMs: Long = 1500) {
    companion object {
        const val USER_AGENT = "Posdater-Android/1.0"
        const val MAX_FEED_BYTES = 8 * 1024 * 1024
        private const val MAX_ATTEMPTS = 3
        private const val BACKOFF_BASE_MS = 3000L
        private const val MAX_BACKOFF_MS = 60_000L
        private const val STRIKES = 3
        private const val TIMEOUT_MS = 15_000
    }

    private val locks = ConcurrentHashMap<String, Mutex>()
    private val last = ConcurrentHashMap<String, Long>()
    private val strikes = ConcurrentHashMap<String, Int>()

    private fun host(url: String) = (try { URI(url).host } catch (_: Exception) { null } ?: url).lowercase()

    suspend fun get(
        url: String,
        accept: String = "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8",
        maxBytes: Int = MAX_FEED_BYTES,
        headers: Map<String, String> = emptyMap(),
    ): ByteArray {
        val h = host(url)
        if ((strikes[h] ?: 0) >= STRIKES) throw HostRateLimited("$h is rate-limiting; skipped this pass")
        var lastError: Exception? = null
        for (attempt in 1..MAX_ATTEMPTS) {
            val result = locks.getOrPut(h) { Mutex() }.withLock {
                val gap = System.currentTimeMillis() - (last[h] ?: 0L)
                if (gap < hostIntervalMs) delay(hostIntervalMs - gap)
                try {
                    withContext(Dispatchers.IO) { request(url, accept, maxBytes, headers) }
                } finally {
                    last[h] = System.currentTimeMillis()
                }
            }
            when (result) {
                is Response.Ok -> { strikes.remove(h); return result.body }
                is Response.Retry -> {
                    lastError = FeedError("HTTP ${result.status}")
                    val throttled = (strikes[h] ?: 0) >= STRIKES
                    if (attempt < MAX_ATTEMPTS && !throttled) {
                        delay(result.retryAfterMs ?: minOf(MAX_BACKOFF_MS, BACKOFF_BASE_MS shl (attempt - 1)))
                        continue
                    }
                    if (result.status == 429) strikes.merge(h, 1, Int::plus)
                    throw FeedError("HTTP ${result.status} after $attempt attempt(s)")
                }
                is Response.Failed -> {
                    lastError = result.error
                    if (attempt == MAX_ATTEMPTS) break
                    delay(minOf(MAX_BACKOFF_MS, BACKOFF_BASE_MS shl (attempt - 1)))
                }
            }
        }
        throw FeedError("request failed: ${lastError?.message ?: "unknown error"}")
    }

    private sealed class Response {
        class Ok(val body: ByteArray) : Response()
        class Retry(val status: Int, val retryAfterMs: Long?) : Response()
        class Failed(val error: Exception) : Response()
    }

    private fun request(url: String, accept: String, maxBytes: Int, headers: Map<String, String>): Response {
        var target = url
        // HttpURLConnection will not follow http<->https redirects; do it by hand.
        repeat(5) {
            val conn = try {
                (URL(target).openConnection() as HttpURLConnection)
            } catch (e: IOException) {
                return Response.Failed(e)
            }
            try {
                conn.instanceFollowRedirects = false
                conn.connectTimeout = TIMEOUT_MS
                conn.readTimeout = TIMEOUT_MS
                conn.setRequestProperty("User-Agent", headers["User-Agent"] ?: USER_AGENT)
                conn.setRequestProperty("Accept", accept)
                headers.forEach { (k, v) -> if (k != "User-Agent") conn.setRequestProperty(k, v) }
                val status = conn.responseCode
                if (status in 300..399) {
                    val loc = conn.getHeaderField("Location") ?: return Response.Failed(IOException("redirect without Location"))
                    val next = URL(URL(target), loc).toString()
                    if (FeedParser.safeUrl(next) == null) return Response.Failed(IOException("redirect to a non-http URL"))
                    target = next
                    return@repeat
                }
                if (status == 429 || status >= 500) {
                    val ra = conn.getHeaderField("Retry-After")?.trim()?.toLongOrNull()
                    return Response.Retry(status, ra?.let { minOf(MAX_BACKOFF_MS, it * 1000) })
                }
                if (status !in 200..299) throw FeedError("HTTP $status")
                val declared = conn.contentLengthLong
                if (declared > maxBytes) throw FeedError("response is $declared bytes, over the cap")
                conn.inputStream.use { input ->
                    val buf = java.io.ByteArrayOutputStream()
                    val chunk = ByteArray(16 * 1024)
                    while (true) {
                        val n = input.read(chunk)
                        if (n < 0) break
                        buf.write(chunk, 0, n)
                        if (buf.size() > maxBytes) throw FeedError("response exceeds the size cap")
                    }
                    return Response.Ok(buf.toByteArray())
                }
            } catch (e: FeedError) {
                throw e
            } catch (e: IOException) {
                return Response.Failed(e)
            } finally {
                conn.disconnect()
            }
        }
        return Response.Failed(IOException("too many redirects"))
    }

    // ------------------------------------------------------------ discovery

    private val commonPaths = listOf("/feed", "/feed/", "/rss", "/rss.xml", "/atom.xml", "/index.xml", "/feed.xml")

    /** A homepage, a page advertising a feed, or a feed itself -> the feed URL. */
    suspend fun discoverFeedUrl(url: String): String {
        suspend fun tryGet(u: String): ByteArray? = try { get(u) } catch (_: Exception) { null }

        val body = tryGet(url)
        if (body != null && FeedParser.looksLikeFeed(body)) return url
        if (body != null) {
            val doc = try { Jsoup.parse(String(body, Charsets.UTF_8), url) } catch (_: Exception) { null }
            doc?.select("link[rel~=(?i)alternate][href]")
                ?.filter { it.attr("type").lowercase() in setOf("application/rss+xml", "application/atom+xml") }
                ?.forEach { link ->
                    val candidate = link.absUrl("href")
                    val found = tryGet(candidate)
                    if (found != null && FeedParser.looksLikeFeed(found)) return candidate
                }
        }
        val uri = URI(url)
        val root = "${uri.scheme}://${uri.host}"
        val base = if (url.endsWith("/")) url else "$url/"
        val candidates = LinkedHashSet<String>()
        for (p in commonPaths) {
            candidates += URI(base).resolve(p.removePrefix("/")).toString()
            candidates += root + p
        }
        if (uri.host?.endsWith("github.com") == true) {
            candidates += listOf(base + "releases.atom", base + "tags.atom", base + "commits.atom")
        }
        candidates.remove(url)
        var emptyFallback: String? = null
        for (c in candidates) {
            val found = tryGet(c) ?: continue
            if (!FeedParser.looksLikeFeed(found)) continue
            val count = try { FeedParser.parse(found).size } catch (_: Exception) { 0 }
            if (count > 0) return c
            if (emptyFallback == null) emptyFallback = c
        }
        return emptyFallback ?: throw FeedError("no RSS or Atom feed found at $url")
    }

    private val ytPatterns = listOf(
        Regex("<link rel=\"canonical\" href=\"https://www\\.youtube\\.com/channel/(UC[A-Za-z0-9_-]{22})\""),
        Regex("\"externalId\":\"(UC[A-Za-z0-9_-]{22})\""),
        Regex("\"channelId\":\"(UC[A-Za-z0-9_-]{22})\""),
        Regex("<meta itemprop=\"(?:channelId|identifier)\" content=\"(UC[A-Za-z0-9_-]{22})\""),
    )

    /** YouTube feeds take only the UC… id; the channel page carries it. */
    suspend fun resolveYoutubeChannel(pageUrl: String): String {
        val h = host(pageUrl)
        if (h !in setOf("youtube.com", "www.youtube.com", "m.youtube.com")) throw FeedError("$pageUrl is not a youtube.com URL")
        val body = get(pageUrl, accept = "text/html", maxBytes = 3 * 1024 * 1024, headers = mapOf(
            "User-Agent" to "Mozilla/5.0 (Linux; Android 14) Posdater",
            "Accept-Language" to "en",
            "Cookie" to "CONSENT=YES+1; SOCS=CAI",
        ))
        val text = String(body, Charsets.UTF_8)
        for (p in ytPatterns) p.find(text)?.let { return it.groupValues[1] }
        throw FeedError("no channel id found on $pageUrl")
    }
}
