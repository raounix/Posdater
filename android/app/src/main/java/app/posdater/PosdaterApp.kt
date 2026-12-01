package app.posdater

import android.app.Application
import app.posdater.data.Repo
import app.posdater.work.Notifier
import app.posdater.work.Scheduler

class PosdaterApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Repo.init(this)
        Notifier.createChannels(this)
        Scheduler.scheduleAll(this)
    }
}
