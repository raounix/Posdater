package app.posdater.data

import java.util.concurrent.ConcurrentHashMap

data class Rule(
    val id: Long,
    val action: String, // "mute" | "require"
    val pattern: String,
    val sourceId: Long?,
    val sourceValue: String? = null,
)

/**
 * Mute and require rules, applied as posts arrive. Case-insensitive, whole
 * words (muting "AI" does not mute "maintain"), over title, author and
 * excerpt. Port of posdater/rules.py.
 */
object Rules {
    private val cache = ConcurrentHashMap<String, Regex>()

    private fun compile(pattern: String) = cache.getOrPut(pattern) {
        // (?U): \w is Unicode, so Persian and Arabic words have edges too.
        Regex("(?iU)(?<!\\w)" + Regex.escape(pattern) + "(?!\\w)")
    }

    fun matches(pattern: String, text: String) = compile(pattern).containsMatchIn(text)

    private fun haystack(p: Post) = listOfNotNull(p.title, p.author, p.summary).joinToString(" \n ")

    /** Returns (kept, filtered). */
    fun split(posts: List<Post>, rules: List<Rule>): Pair<List<Post>, List<Post>> {
        if (rules.isEmpty()) return posts to emptyList()
        val globalMutes = rules.filter { it.action == "mute" && it.sourceId == null }.map { it.pattern }
        val sourceMutes = rules.filter { it.action == "mute" && it.sourceId != null }.groupBy({ it.sourceId }, { it.pattern })
        val requires = rules.filter { it.action == "require" && it.sourceId != null }.groupBy({ it.sourceId }, { it.pattern })
        val kept = mutableListOf<Post>()
        val filtered = mutableListOf<Post>()
        for (p in posts) {
            val text = haystack(p)
            val mutes = globalMutes + (sourceMutes[p.sourceId] ?: emptyList())
            val needed = requires[p.sourceId]
            val drop = mutes.any { matches(it, text) } || (needed != null && needed.none { matches(it, text) })
            if (drop) filtered += p else kept += p
        }
        return kept to filtered
    }
}
