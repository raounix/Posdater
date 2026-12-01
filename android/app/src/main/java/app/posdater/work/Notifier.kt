package app.posdater.work

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import app.posdater.R
import app.posdater.data.PlanStatus
import app.posdater.data.PostRow
import app.posdater.ui.MainActivity

object Notifier {
    private const val CH_NEW = "new_posts"
    private const val CH_PLAN = "daily_plan"
    private const val ID_NEW = 1
    private const val ID_PLAN = 2

    fun createChannels(context: Context) {
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH_NEW, "New posts", NotificationManager.IMPORTANCE_LOW).apply {
            description = "When a background check finds new posts"
        })
        nm.createNotificationChannel(NotificationChannel(CH_PLAN, "Daily reading plan", NotificationManager.IMPORTANCE_DEFAULT).apply {
            description = "Today's reading in the morning, and a reminder in the afternoon"
        })
    }

    private fun allowed(context: Context) = Build.VERSION.SDK_INT < 33 ||
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    private fun openApp(context: Context, tab: String): PendingIntent =
        PendingIntent.getActivity(
            context, tab.hashCode(),
            Intent(context, MainActivity::class.java).putExtra(MainActivity.EXTRA_TAB, tab)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

    fun newPosts(context: Context, posts: List<PostRow>, total: Int) {
        if (!allowed(context) || posts.isEmpty()) return
        val style = NotificationCompat.InboxStyle()
        posts.take(5).forEach { style.addLine(it.title) }
        if (total > 5) style.setSummaryText("+${total - 5} more")
        val n = NotificationCompat.Builder(context, CH_NEW)
            .setSmallIcon(R.drawable.ic_launcher_foreground)
            .setContentTitle("$total new post${if (total == 1) "" else "s"}")
            .setContentText(posts.first().title)
            .setStyle(style)
            .setContentIntent(openApp(context, "unread"))
            .setAutoCancel(true)
            .setNumber(total)
            .build()
        NotificationManagerCompat.from(context).notify(ID_NEW, n)
    }

    fun plan(context: Context, plan: PlanStatus, reminder: Boolean) {
        if (!allowed(context) || plan.items.isEmpty()) return
        val left = plan.items.filter { !it.read }
        if (reminder && left.isEmpty()) return
        val topic = plan.topic?.let { " · ${it.replaceFirstChar(Char::uppercase)}" } ?: ""
        val title = if (reminder) "⏰ ${left.size} of ${plan.total} left today"
                    else "📚 Today's reading$topic"
        val text = buildString {
            append("${if (reminder) left.size else plan.total} posts · about ${plan.minutesLeft} min")
            if (plan.streak > 0) append(" · 🔥 ${plan.streak}")
        }
        val style = NotificationCompat.InboxStyle().setBigContentTitle(title)
        (if (reminder) left else plan.items).forEachIndexed { i, p ->
            style.addLine("${i + 1}. ${p.title}")
        }
        style.setSummaryText(text)
        val n = NotificationCompat.Builder(context, CH_PLAN)
            .setSmallIcon(R.drawable.ic_launcher_foreground)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(style)
            .setContentIntent(openApp(context, "today"))
            .setAutoCancel(true)
            .build()
        NotificationManagerCompat.from(context).notify(ID_PLAN, n)
    }
}
