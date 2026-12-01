package app.posdater.work

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import app.posdater.data.DesktopSync
import app.posdater.data.Repo
import java.time.Duration
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.util.concurrent.TimeUnit

/** Background check for new posts, on WorkManager's schedule (survives reboots). */
class SyncWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        Repo.init(applicationContext)
        return try {
            Repo.sync()
            // Then exchange state with the desktop, if paired and reachable.
            // Away from home it simply is not, and that is fine.
            if (DesktopSync.config() != null) runCatching { DesktopSync.sync() }
            if (Repo.appSettings().notifyNew) {
                val fresh = Repo.store.unnotified(20)
                if (fresh.isNotEmpty()) Notifier.newPosts(applicationContext, fresh, fresh.size)
            }
            Repo.store.markNotified()
            Result.success()
        } catch (e: Exception) {
            Result.retry()
        }
    }
}

/**
 * The morning plan and the afternoon reminder: a 24-hour periodic job whose
 * first run is aligned to the configured time. WorkManager has no "every day
 * at 09:00", and Doze may shift it by some minutes, which is fine here.
 */
class PlanWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        Repo.init(applicationContext)
        val reminder = inputData.getBoolean(KEY_REMINDER, false)
        val settings = Repo.planSettings()
        val today = LocalDate.now()
        if (Repo.appSettings().notifyPlan && Planner.isWorkday(settings, today)) {
            // A morning sync first, so the plan picks from fresh posts -- and a
            // desktop sync, so a plan already made there is the one you get.
            if (!reminder) runCatching { Repo.sync() }.also { Repo.store.markNotified() }
            if (DesktopSync.config() != null) runCatching { DesktopSync.sync() }
            val plan = Repo.buildPlan(today)
            if (!reminder && DesktopSync.config() != null) runCatching { DesktopSync.sync() }
            Notifier.plan(applicationContext, Repo.planStatus(today).takeIf { it.total > 0 } ?: plan, reminder)
        }
        return Result.success()
    }

    companion object { const val KEY_REMINDER = "reminder" }
}

private typealias Planner = app.posdater.data.Planner

object Scheduler {
    private const val SYNC = "sync"
    private const val MORNING = "plan-morning"
    private const val REMINDER = "plan-reminder"

    fun scheduleAll(context: Context) {
        scheduleSync(context, replace = false)
        schedulePlan(context, reminder = false, replace = false)
        schedulePlan(context, reminder = true, replace = false)
    }

    fun scheduleSync(context: Context, replace: Boolean = true) {
        val hours = Repo.appSettings().syncHours.coerceIn(1, 24).toLong()
        val request = PeriodicWorkRequestBuilder<SyncWorker>(hours, TimeUnit.HOURS)
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setInitialDelay(15, TimeUnit.MINUTES)
            .build()
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(
            SYNC, if (replace) ExistingPeriodicWorkPolicy.UPDATE else ExistingPeriodicWorkPolicy.KEEP, request)
    }

    private fun parseTime(raw: String, fallback: LocalTime) =
        runCatching { LocalTime.parse(raw.trim().padStart(5, '0')) }.getOrDefault(fallback)

    fun schedulePlan(context: Context, reminder: Boolean, replace: Boolean = true) {
        val s = Repo.planSettings()
        val at = if (reminder) parseTime(s.reminder, LocalTime.of(15, 30)) else parseTime(s.morning, LocalTime.of(9, 0))
        val now = LocalDateTime.now()
        var next = now.toLocalDate().atTime(at)
        if (!next.isAfter(now.plusSeconds(30))) next = next.plusDays(1)
        val delay = Duration.between(now, next)
        val request = PeriodicWorkRequestBuilder<PlanWorker>(24, TimeUnit.HOURS)
            .setInitialDelay(delay.toMillis(), TimeUnit.MILLISECONDS)
            .setInputData(workDataOf(PlanWorker.KEY_REMINDER to reminder))
            .build()
        // A changed time needs a fresh schedule; at app start, keep the one running.
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(
            if (reminder) REMINDER else MORNING,
            if (replace) ExistingPeriodicWorkPolicy.CANCEL_AND_REENQUEUE else ExistingPeriodicWorkPolicy.KEEP,
            request,
        )
    }

    fun rescheduleAll(context: Context) {
        scheduleSync(context)
        schedulePlan(context, reminder = false)
        schedulePlan(context, reminder = true)
    }
}
