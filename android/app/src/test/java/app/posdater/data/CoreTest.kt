package app.posdater.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant
import java.time.LocalDate
import java.time.temporal.ChronoUnit

class ParserTest {
    private val medium = """<?xml version="1.0"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"
     xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
  <item><title>Full post</title><link>https://medium.com/p/aaa</link>
    <guid>https://medium.com/p/aaa</guid><dc:creator>Ann</dc:creator>
    <pubDate>Wed, 02 Oct 2002 08:00:00 GMT</pubDate>
    <content:encoded><![CDATA[<figure><img src="https://cdn-images-1.medium.com/max/1024/a.png"/></figure>
      <p>Hello <strong>world</strong>.</p><script>alert(1)</script><p onclick="x()">x</p>
      <a href="javascript:alert(1)">bad</a>
      <img src="https://medium.com/_/stat?event=post" width="1" height="1"/>]]></content:encoded>
  </item>
  <item><title>Excerpt only</title><link>https://medium.com/p/bbb</link>
    <description><![CDATA[<p>Short teaser.</p> Continue reading on Medium »]]></description>
  </item>
  <item><title>No link</title></item>
  <item><title>Bad scheme</title><link>javascript:alert(1)</link></item>
</channel></rss>""".toByteArray()

    private val youtube = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">
  <entry><title>A video</title><link rel="alternate" href="https://www.youtube.com/watch?v=x"/>
    <id>yt:video:x</id><published>2026-08-01T10:00:00+00:00</published>
    <author><name>Chan</name></author>
    <media:group>
      <media:thumbnail url="https://i.ytimg.com/vi/x/hqdefault.jpg" width="480" height="360"/>
      <media:description>Line one &lt;b&gt;
Line two</media:description>
    </media:group>
  </entry>
</feed>""".toByteArray()

    @Test fun rssWithBodyIsCleaned() {
        val posts = FeedParser.parse(medium)
        assertEquals(listOf("Full post", "Excerpt only"), posts.map { it.title })
        val full = posts[0]
        assertEquals("Ann", full.author)
        assertEquals("2002-10-02T08:00:00Z", full.published)
        assertTrue(full.content!!.contains("<strong>world</strong>"))
        assertFalse(full.content!!.contains("script"))
        assertFalse(full.content!!.contains("alert"))
        assertFalse(full.content!!.contains("onclick"))
        assertFalse(full.content!!.contains("_/stat"))
        assertEquals("https://cdn-images-1.medium.com/max/1024/a.png", full.image)
        assertEquals("Short teaser.", posts[1].summary)
    }

    @Test fun youtubeDescriptionAndThumbnail() {
        val v = FeedParser.parse(youtube).single()
        assertEquals("yt:video:x", v.guid)
        assertEquals("Chan", v.author)
        assertEquals("https://i.ytimg.com/vi/x/hqdefault.jpg", v.image)
        assertTrue(v.content!!.contains("Line one &lt;b&gt;"))
        assertEquals("2026-08-01T10:00:00Z", v.published)
    }

    @Test fun malformedXmlIsAFeedError() {
        try { FeedParser.parse("<rss><item>".toByteArray()); throw AssertionError("no error") } catch (_: FeedError) {}
        assertFalse(FeedParser.looksLikeFeed("<html><body>hi</body></html>".toByteArray()))
        assertTrue(FeedParser.looksLikeFeed(youtube))
    }

    @Test fun dates() {
        assertEquals("2026-12-01T10:00:00Z", FeedParser.toIso("Tue, 01 Dec 2026 10:00:00 GMT"))
        assertEquals("2026-12-01T08:30:00Z", FeedParser.toIso("2026-12-01T12:00:00+03:30"))
        assertNull(FeedParser.toIso("not a date"))
    }
}

class HtmlTest {
    @Test fun relativeUrlsAreResolved() {
        val c = Html.sanitize("<img src=\"/img/a.png\"><a href=\"/x\">x</a>", "https://blog.test/posts/1")
        assertTrue(c.html.contains("https://blog.test/img/a.png"))
        assertTrue(c.html.contains("https://blog.test/x"))
        assertEquals("https://blog.test/img/a.png", c.firstImage)
    }

    @Test fun textHelpers() {
        assertEquals("a b & c", Html.toText("<p>a</p><p>b &amp; c</p>"))
        assertTrue(Html.excerpt("word ".repeat(200), 50).endsWith("…"))
        assertNull(Html.minutes(500))
        assertEquals(4, Html.minutes(8000))
    }
}

class SourcesTest {
    @Test fun normalisation() {
        assertEquals(Kinds.MEDIUM_USER to "@ann", normalize("medium_user", "Ann"))
        assertEquals(Kinds.MEDIUM_USER to "@ann", normalize("medium_user", "https://medium.com/@Ann"))
        assertEquals(Kinds.MEDIUM_TAG to "machine-learning", normalize("medium_tag", "Machine Learning"))
        assertEquals(Kinds.YOUTUBE to "UC" + "a".repeat(22), normalize("youtube", "https://youtube.com/channel/UC" + "a".repeat(22)))
        assertEquals(Kinds.RSS to "https://blog.test", normalize("rss", "blog.test"))
    }

    @Test fun valuesCannotReshapeUrls() {
        for (bad in listOf("@../x", "@a/b", "@a?b", "@")) {
            try { normalize("medium_user", bad); throw AssertionError(bad) } catch (_: InvalidSource) {}
        }
        try { normalize("rss", "javascript:alert(1)"); throw AssertionError() } catch (_: InvalidSource) {}
    }

    @Test fun inferenceAndYoutubePages() {
        assertEquals(Kinds.MEDIUM_USER, inferKind("@x"))
        assertEquals(Kinds.YOUTUBE, inferKind("https://www.youtube.com/@name"))
        assertEquals(Kinds.MEDIUM_TAG, inferKind("https://medium.com/tag/python"))
        assertEquals(Kinds.RSS, inferKind("https://blog.test"))
        assertEquals("https://www.youtube.com/@name", youtubePageUrl("https://m.youtube.com/@name"))
        assertNull(youtubePageUrl("UC" + "a".repeat(22)))
        assertNull(youtubePageUrl("https://evil.test/@name"))
    }

    @Test fun feedUrlsRoundTrip() {
        for ((k, v) in listOf(Kinds.MEDIUM_TAG to "python", Kinds.MEDIUM_USER to "@ann", Kinds.MEDIUM_PUB to "some-pub",
                              Kinds.YOUTUBE to "UC" + "b".repeat(22), Kinds.RSS to "https://blog.test/feed")) {
            assertEquals(k to v, fromFeedUrl(feedUrl(k, v)))
        }
        assertEquals("github.com/x/y", prettySource(Kinds.RSS, "https://github.com/x/y/releases.atom"))
    }
}

class RulesTest {
    private fun post(guid: String, title: String, source: Long) = Post(guid, title, "https://x.test/$guid", sourceId = source)

    @Test fun wholeWordsAnyScript() {
        assertTrue(Rules.matches("AI", "What ai can do"))
        assertFalse(Rules.matches("AI", "How to maintain code"))
        assertTrue(Rules.matches("c++", "Modern C++ tips"))
        assertTrue(Rules.matches("امنیت", "مقاله درباره امنیت وب"))
        assertFalse(Rules.matches("امن", "مقاله درباره امنیت وب"))
    }

    @Test fun muteAndRequire() {
        val rules = listOf(Rule(1, "mute", "crypto", null), Rule(2, "require", "transformer", 2))
        val posts = listOf(post("a", "Crypto is back", 1), post("b", "Python tips", 1),
            post("c", "Transformers explained", 2), post("d", "A transformer from scratch", 2), post("e", "Forests", 2))
        val (kept, filtered) = Rules.split(posts, rules)
        assertEquals(listOf("b", "d"), kept.map { it.guid })
        assertEquals(listOf("a", "c", "e"), filtered.map { it.guid })
    }
}

class PlannerTest {
    private val now = Instant.parse("2026-12-01T12:00:00Z")
    private fun c(guid: String, source: Long, daysAgo: Long = 1, starred: Boolean = false, chars: Int? = 8000) =
        Candidate(guid, source, starred, now.minus(daysAgo, ChronoUnit.DAYS).toString(), chars)

    @Test fun savedThenFitsThenNewest() {
        val cands = listOf(c("old-saved", 1, 20, starred = true), c("huge", 1, 0, chars = 120_000),
            c("teaser", 1, 0, chars = 300), c("fits", 1, 2))
        assertEquals(listOf("old-saved", "fits", "teaser", "huge"), Planner.pick(cands, 4, PlanSettings(), null, now = now))
    }

    @Test fun topicFirstOnePerSourceThenFill() {
        val cands = listOf(c("s1a", 1, 0), c("s1b", 1, 1), c("s2a", 2, 0), c("js", 3, 0))
        assertEquals(listOf("s1a", "s2a"), Planner.pick(cands, 2, PlanSettings(), setOf(1L, 2L), now = now))
        assertEquals(3, Planner.pick(cands.filter { it.sourceId != 2L }, 3, PlanSettings(), setOf(2L), now = now).size)
    }

    @Test fun streak() {
        val today = LocalDate.of(2026, 12, 1)
        val days = listOf(Triple("2026-12-01", 3, 1), Triple("2026-11-30", 3, 3), Triple("2026-11-28", 2, 2), Triple("2026-11-27", 3, 2))
        assertEquals(2, Planner.streak(days, today))      // today in progress, gap on 29th skipped, 27th broke it
        assertEquals(3, Planner.streak(listOf(Triple("2026-12-01", 3, 3)) + days.drop(1), today))
    }
}
