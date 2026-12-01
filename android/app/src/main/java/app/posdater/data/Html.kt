package app.posdater.data

import org.jsoup.Jsoup
import org.jsoup.nodes.Document
import org.jsoup.safety.Cleaner
import org.jsoup.safety.Safelist

/**
 * Feed bodies are third-party HTML. They are cleaned against an allow-list
 * (jsoup's relaxed set: text, links, images, lists, tables, code) and shown in
 * a WebView with JavaScript off, so a hostile feed has nothing to run.
 */
object Html {
    private const val MAX_CHARS = 300_000
    // Characters of stored HTML per minute: ~230 words a minute, ~6
    // characters a word, markup being roughly a third of a Medium body.
    private const val CHARS_PER_MINUTE = 230 * 6 / 0.65
    /** Shorter than this is a teaser (Medium tag feeds), not the post. */
    const val TEASER_CHARS = 1500

    private val safelist: Safelist = Safelist.relaxed()
        .addTags("figure", "figcaption", "hr", "mark", "s", "del", "ins", "kbd", "abbr")
        .addAttributes("abbr", "title")
        .removeTags("div", "span")
        .addProtocols("a", "href", "http", "https")
        .addProtocols("img", "src", "http", "https")

    data class Cleaned(val html: String, val firstImage: String?)

    fun sanitize(raw: String?, baseUrl: String): Cleaned {
        if (raw.isNullOrBlank()) return Cleaned("", null)
        val dirty: Document = Jsoup.parseBodyFragment(raw.take(MAX_CHARS), baseUrl)
        // Medium's tracking pixel: a 1x1 image at the end of every post.
        dirty.select("img[width=1], img[src*=/_/stat]").remove()
        val first = dirty.select("img[src]").asSequence()
            .map { it.absUrl("src") }
            .firstOrNull { it.startsWith("https://") || it.startsWith("http://") }
        val clean = Cleaner(safelist).clean(dirty)
        clean.select("a[href]").forEach { it.attr("rel", "noopener noreferrer nofollow") }
        return Cleaned(clean.body().html().trim(), first)
    }

    fun toText(raw: String?): String {
        if (raw.isNullOrBlank()) return ""
        if ('<' !in raw && '&' !in raw) return raw.replace(Regex("\\s+"), " ").trim()
        return Jsoup.parse(raw.take(MAX_CHARS)).text().replace(Regex("\\s+"), " ").trim()
    }

    fun excerpt(raw: String?, limit: Int = 280): String {
        val text = toText(raw)
        if (text.length <= limit) return text
        val cut = text.take(limit).substringBeforeLast(' ')
        return cut.trimEnd(',', '.', ';', ':', '-', '–', ' ') + "…"
    }

    /** Estimated reading time, or null when only a teaser is stored. */
    fun minutes(bodyChars: Int?): Int? {
        if (bodyChars == null || bodyChars < TEASER_CHARS) return null
        return maxOf(1, Math.round(bodyChars / CHARS_PER_MINUTE).toInt())
    }
}
