package app.posdater.data

import org.w3c.dom.Element
import org.w3c.dom.Node
import java.io.ByteArrayInputStream
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import javax.xml.parsers.DocumentBuilderFactory

data class Post(
    val guid: String,
    val title: String,
    val url: String,
    val author: String? = null,
    val published: String? = null, // ISO-8601 UTC
    val sourceId: Long? = null,
    val summary: String? = null,
    val content: String? = null,
    val image: String? = null,
)

class FeedError(message: String) : Exception(message)

/** RSS 2.0 and Atom, with bodies and lead images. Port of posdater/feeds.py. */
object FeedParser {
    private const val ATOM = "http://www.w3.org/2005/Atom"
    private const val DC = "http://purl.org/dc/elements/1.1/"
    private const val MEDIA = "http://search.yahoo.com/mrss/"
    private const val CONTENT = "http://purl.org/rss/1.0/modules/content/"

    /** Medium closes every excerpt with "Continue reading on Medium »". */
    private val CONTINUE_READING = Regex("\\s*Continue reading on .{1,120}?»\\s*$")

    private fun builder() = DocumentBuilderFactory.newInstance().apply {
        isNamespaceAware = true
        isExpandEntityReferences = false
        // Not every platform parser knows every feature; refusing DOCTYPEs is
        // best effort here and Android's parser never fetches external entities.
        for (feature in listOf(
            "http://apache.org/xml/features/disallow-doctype-decl" to true,
            "http://xml.org/sax/features/external-general-entities" to false,
            "http://xml.org/sax/features/external-parameter-entities" to false,
        )) try { setFeature(feature.first, feature.second) } catch (_: Exception) {}
    }.newDocumentBuilder()

    fun parseDocument(bytes: ByteArray): Element = try {
        builder().parse(ByteArrayInputStream(bytes)).documentElement
    } catch (e: Exception) {
        throw FeedError("malformed XML: ${e.message}")
    }

    fun looksLikeFeed(bytes: ByteArray): Boolean = try {
        val root = parseDocument(bytes)
        root.localName == "rss" || root.localName == "RDF" || (root.localName == "feed" && root.namespaceURI == ATOM)
    } catch (_: FeedError) { false }

    fun parse(bytes: ByteArray): List<Post> {
        val root = parseDocument(bytes)
        return if (root.localName == "feed" && root.namespaceURI == ATOM) {
            children(root, "entry", ATOM).mapNotNull(::atomEntry)
        } else {
            descendants(root, "item").mapNotNull(::rssItem)
        }
    }

    // ------------------------------------------------------------------ RSS

    private fun rssItem(item: Element): Post? {
        val title = text(child(item, "title"))
        val url = safeUrl(text(child(item, "link")))
        if (title == null || url == null) return null
        val guid = text(child(item, "guid")) ?: url
        val description = text(child(item, "description"))
        val body = text(child(item, "encoded", CONTENT)) ?: description
        val (summary, content, image) = bodyFields(description ?: body, body, url)
        return Post(
            guid = guid, title = title, url = url,
            author = text(child(item, "creator", DC)) ?: text(child(item, "author")),
            published = toIso(text(child(item, "pubDate")) ?: text(child(item, "date", DC))),
            summary = summary, content = content,
            image = mediaImage(item) ?: image,
        )
    }

    // ----------------------------------------------------------------- Atom

    private fun atomEntry(entry: Element): Post? {
        val title = text(child(entry, "title", ATOM))
        val url = children(entry, "link", ATOM)
            .firstOrNull { (it.getAttribute("rel").ifEmpty { "alternate" }) == "alternate" && safeUrl(it.getAttribute("href")) != null }
            ?.let { safeUrl(it.getAttribute("href")) }
        if (title == null || url == null) return null
        val guid = text(child(entry, "id", ATOM)) ?: url
        val author = child(entry, "author", ATOM)?.let { text(child(it, "name", ATOM)) }
        val published = toIso(text(child(entry, "published", ATOM)) ?: text(child(entry, "updated", ATOM)))
        var summarySrc = text(child(entry, "summary", ATOM))
        var bodySrc = text(child(entry, "content", ATOM))
        if (summarySrc == null && bodySrc == null) {
            // YouTube: the description lives in media:group, as plain text.
            child(entry, "group", MEDIA)?.let { text(child(it, "description", MEDIA)) }?.let { desc ->
                summarySrc = desc
                bodySrc = desc.lines().filter { it.isNotBlank() }
                    .joinToString("") { "<p>" + escape(it) + "</p>" }
            }
        }
        val (summary, content, image) = bodyFields(summarySrc ?: bodySrc, bodySrc ?: summarySrc, url)
        return Post(guid = guid, title = title, url = url, author = author, published = published,
            summary = summary, content = content, image = mediaImage(entry) ?: image)
    }

    // -------------------------------------------------------------- helpers

    private fun bodyFields(summarySrc: String?, bodySrc: String?, base: String): Triple<String?, String?, String?> {
        val cleaned = Html.sanitize(bodySrc, base)
        val summary = summarySrc?.let { Html.excerpt(CONTINUE_READING.replace(Html.toText(it), "")) }
        return Triple(summary?.ifBlank { null }, cleaned.html.ifBlank { null }, cleaned.firstImage)
    }

    private fun mediaImage(el: Element): String? {
        val all = descendants(el, null)
        all.firstOrNull { it.namespaceURI == MEDIA && it.localName == "thumbnail" && safeUrl(it.getAttribute("url")) != null }
            ?.let { return safeUrl(it.getAttribute("url")) }
        all.firstOrNull {
            it.namespaceURI == MEDIA && it.localName == "content" &&
                (it.getAttribute("medium") == "image" || it.getAttribute("type").startsWith("image/")) &&
                safeUrl(it.getAttribute("url")) != null
        }?.let { return safeUrl(it.getAttribute("url")) }
        children(el, "enclosure").firstOrNull {
            it.getAttribute("type").startsWith("image/") && safeUrl(it.getAttribute("url")) != null
        }?.let { return safeUrl(it.getAttribute("url")) }
        return null
    }

    /** Only http(s) links survive: a feed must not hand us javascript: or data:. */
    fun safeUrl(raw: String?): String? {
        val v = raw?.trim() ?: return null
        val scheme = v.substringBefore(':', "").lowercase()
        return if (scheme == "http" || scheme == "https") v else null
    }

    private val RFC_1123 = DateTimeFormatter.RFC_1123_DATE_TIME

    fun toIso(raw: String?): String? {
        val v = raw?.trim()?.ifEmpty { null } ?: return null
        val instant: Instant? = try { ZonedDateTime.parse(v, RFC_1123).toInstant() } catch (_: Exception) { null }
            ?: try { OffsetDateTime.parse(v).toInstant() } catch (_: Exception) { null }
            ?: try { Instant.parse(v) } catch (_: Exception) { null }
            // RFC 822 with a named zone RFC_1123 does not know, e.g. "EST".
            ?: try { ZonedDateTime.parse(v.replace(Regex(" [A-Z]{3,4}$"), " GMT"), RFC_1123).toInstant() } catch (_: Exception) { null }
        return instant?.truncatedTo(ChronoUnit.SECONDS)?.toString()
    }

    private fun matches(n: Node, name: String?, ns: String?): Boolean =
        n is Element && (name == null || (n.localName ?: n.nodeName) == name) &&
            (ns == null || n.namespaceURI == ns)

    private fun child(el: Element, name: String, ns: String? = null): Element? {
        var n = el.firstChild
        while (n != null) {
            if (matches(n, name, ns) && (ns != null || n.namespaceURI == null || n.namespaceURI == "")) return n as Element
            n = n.nextSibling
        }
        // Namespace-less lookups also accept a namespaced element of that name
        // (RSS 1.0 puts <title> in its own namespace).
        if (ns == null) {
            n = el.firstChild
            while (n != null) {
                if (matches(n, name, null)) return n as Element
                n = n.nextSibling
            }
        }
        return null
    }

    private fun children(el: Element, name: String, ns: String? = null): List<Element> {
        val out = mutableListOf<Element>()
        var n = el.firstChild
        while (n != null) {
            if (matches(n, name, ns)) out += n as Element
            n = n.nextSibling
        }
        return out
    }

    private fun descendants(el: Element, name: String?): List<Element> {
        val out = mutableListOf<Element>()
        fun walk(node: Node) {
            var n = node.firstChild
            while (n != null) {
                if (n is Element) {
                    if (name == null || (n.localName ?: n.nodeName) == name) out += n
                    walk(n)
                }
                n = n.nextSibling
            }
        }
        walk(el)
        return out
    }

    private fun text(el: Element?): String? = el?.textContent?.trim()?.ifEmpty { null }

    private fun escape(s: String) = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
}
