package app.posdater.data

import org.json.JSONObject
import java.time.DayOfWeek
import java.time.Duration
import java.time.Instant
import java.time.LocalDate

/**
 * The daily reading plan: decide what to read before the free moment comes.
 * Port of posdater/plan.py -- see there for the reasoning.
 */
data class PlanSettings(
    val size: Int = 3,
    val maxMinutes: Int = 20,
    val expireDays: Int = 0,
    /** Monday=1 .. Sunday=7 (java.time) -> topic. */
    val schedule: Map<Int, String> = emptyMap(),
    val morning: String = "09:00",
    val reminder: String = "15:30",
    /** Days the plan notifications fire on. Default Saturday to Thursday. */
    val workdays: Set<Int> = setOf(6, 7, 1, 2, 3, 4),
) {
    fun topicFor(day: LocalDate): String? = schedule[day.dayOfWeek.value]

    fun toJson(): String = JSONObject().apply {
        put("size", size); put("max_minutes", maxMinutes); put("expire_days", expireDays)
        put("schedule", JSONObject(schedule.mapKeys { it.key.toString() }))
        put("morning", morning); put("reminder", reminder)
        put("workdays", workdays.joinToString(","))
    }.toString()

    companion object {
        fun fromJson(raw: String?): PlanSettings {
            if (raw.isNullOrBlank()) return PlanSettings()
            return try {
                val o = JSONObject(raw)
                val sched = o.optJSONObject("schedule")
                val schedule = buildMap {
                    sched?.keys()?.forEach { k ->
                        val t = sched.optString(k).trim()
                        k.toIntOrNull()?.takeIf { it in 1..7 && t.isNotEmpty() }?.let { put(it, t) }
                    }
                }
                PlanSettings(
                    size = o.optInt("size", 3).coerceIn(1, 10),
                    maxMinutes = o.optInt("max_minutes", 20).coerceIn(3, 120),
                    expireDays = o.optInt("expire_days", 0).coerceIn(0, 365),
                    schedule = schedule,
                    morning = o.optString("morning", "09:00"),
                    reminder = o.optString("reminder", "15:30"),
                    workdays = o.optString("workdays", "6,7,1,2,3,4").split(",")
                        .mapNotNull { it.trim().toIntOrNull() }.filter { it in 1..7 }.toSet(),
                )
            } catch (_: Exception) { PlanSettings() }
        }
    }
}

data class Candidate(
    val guid: String,
    val sourceId: Long?,
    val starred: Boolean,
    val published: String?,
    val bodyChars: Int?,
)

data class PlanStatus(
    val day: LocalDate,
    val topic: String?,
    val items: List<PostRow>,
    val done: Int,
    val total: Int,
    val complete: Boolean,
    val minutesLeft: Int,
    val streak: Int,
) {
    val weekday: String get() = day.dayOfWeek.name.lowercase().replaceFirstChar { it.uppercase() }
}

object Planner {
    private fun ageDays(c: Candidate, now: Instant): Double {
        val then = try { Instant.parse(c.published) } catch (_: Exception) { return 30.0 }
        return maxOf(0.0, Duration.between(then, now).toMinutes() / 1440.0)
    }

    fun score(c: Candidate, s: PlanSettings, now: Instant): Double {
        var score = 0.0
        if (c.starred) score += 100 // you already said you want this one
        Html.minutes(c.bodyChars)?.let { score += if (it <= s.maxMinutes) 10 else -15 }
        score -= minOf(ageDays(c, now), 30.0) * 0.5
        return score
    }

    /**
     * Choose the day's guids: saved first, then ones that fit a break, then the
     * newest; one per source while there is a choice; the day's topic first,
     * then anything.
     */
    fun pick(
        candidates: List<Candidate>, size: Int, settings: PlanSettings,
        topicIds: Set<Long>?, exclude: Set<String> = emptySet(), now: Instant = Instant.now(),
    ): List<String> {
        val pool = candidates.filter { it.guid !in exclude }.sortedByDescending { score(it, settings, now) }
        val chosen = mutableListOf<String>()
        fun take(group: List<Candidate>) {
            val used = pool.filter { it.guid in chosen }.map { it.sourceId }.toMutableSet()
            for (c in group) {
                if (chosen.size >= size) return
                if (c.guid !in chosen && c.sourceId !in used) { chosen += c.guid; used += c.sourceId }
            }
            for (c in group) {
                if (chosen.size >= size) return
                if (c.guid !in chosen) chosen += c.guid
            }
        }
        if (topicIds != null) take(pool.filter { it.sourceId in topicIds })
        take(pool)
        return chosen
    }

    /** Finished days in a row; today in progress breaks nothing, days without a plan are skipped. */
    fun streak(days: List<Triple<String, Int, Int>>, today: LocalDate): Int {
        var count = 0
        for ((day, total, done) in days) { // newest first
            val finished = total > 0 && done >= total
            if (day == today.toString() && !finished) continue
            if (!finished) break
            count++
        }
        return count
    }

    fun isWorkday(s: PlanSettings, day: LocalDate) = day.dayOfWeek.value in s.workdays

    val WEEK_FROM_SATURDAY = listOf(
        DayOfWeek.SATURDAY, DayOfWeek.SUNDAY, DayOfWeek.MONDAY, DayOfWeek.TUESDAY,
        DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY, DayOfWeek.FRIDAY,
    )
}
