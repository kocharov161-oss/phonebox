package net.oxog.phonebox.deskpanel

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import androidx.annotation.RequiresApi
import org.json.JSONObject
import java.security.MessageDigest
import java.util.UUID

/** Best-effort OS-scheduled background monitoring of the existing paired read-only view.
 * No operator key, external push service, new network endpoint or privileged action. */
@RequiresApi(Build.VERSION_CODES.R)
internal object IccBackgroundMonitor {
    private const val JOB = 0x494342
    private const val CHANNEL = "icc-background-monitor-v1"
    private const val PREFS = "icc-background-monitor-v1"
    private fun prefs(context: Context) = context.getSharedPreferences(PREFS,Context.MODE_PRIVATE)
    private fun binding(pc: AgentLink.Pc): String =
        MessageDigest.getInstance("SHA-256").digest((pc.id+"\n"+pc.token).toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(java.util.Locale.ROOT,it.toInt() and 255) }

    fun allowed(context: Context): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return false
        val manager = context.getSystemService(NotificationManager::class.java)
        return manager.areNotificationsEnabled() &&
            manager.getNotificationChannel(CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE
    }

    fun enabled(context: Context, pc: AgentLink.Pc): Boolean =
        BuildConfig.REMOTE_VARIANT && pc.remote && prefs(context).getString("binding",null) == binding(pc) &&
            prefs(context).getString("generation",null) != null &&
            context.getSystemService(JobScheduler::class.java).getPendingJob(JOB) != null

    fun enable(context: Context, pc: AgentLink.Pc): Boolean {
        if (!BuildConfig.REMOTE_VARIANT || !pc.remote || !allowed(context)) return false
        val saved = prefs(context).edit().clear().putString("binding",binding(pc))
            .putString("generation",UUID.randomUUID().toString()).putString("states","{}").commit()
        if (!saved) return false
        val job = JobInfo.Builder(JOB,ComponentName(context,IccBackgroundMonitorService::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
            .setPeriodic(15 * 60 * 1000L).setPersisted(true).build()
        val scheduled = runCatching { context.getSystemService(JobScheduler::class.java).schedule(job) == JobScheduler.RESULT_SUCCESS }.getOrDefault(false)
        if (!scheduled) disable(context)
        return scheduled
    }

    fun disable(context: Context) {
        prefs(context).edit().clear().commit()
        context.getSystemService(JobScheduler::class.java).cancel(JOB)
        context.getSystemService(NotificationManager::class.java).cancel(JOB)
    }

    internal fun generation(context: Context, pc: AgentLink.Pc): String? =
        if (BuildConfig.REMOTE_VARIANT && pc.remote && prefs(context).getString("binding",null) == binding(pc))
            prefs(context).getString("generation",null) else null

    internal fun accept(context: Context, generation: String, observations: Map<String,String?>) {
        val p = prefs(context)
        if (p.getString("generation",null) != generation || !allowed(context)) return
        val previous = IccBackgroundSnapshot.restore(p.getString("states","{}") ?: "{}")
        val delta = IccBackgroundSnapshot.advance(previous,observations)
        if (!p.edit().putString("states",JSONObject(delta.states).toString()).commit()) return
        if (delta.newFaults == 0) return
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL,"ICC · Фоновый мониторинг",NotificationManager.IMPORTANCE_DEFAULT))
        val intent = Intent(context,MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        val open = PendingIntent.getActivity(context,JOB,intent,PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notice = Notification.Builder(context,CHANNEL)
            .setSmallIcon(android.R.drawable.stat_notify_more)
            .setContentTitle("ICC · Новое предупреждение")
            .setContentText("Откройте ICC для проверки инфраструктуры.")
            .setContentIntent(open).setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_SECRET)
            .setCategory(Notification.CATEGORY_STATUS).build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        manager.notify(JOB,notice)
    }
}

class IccBackgroundMonitorService : JobService() {
    private val handler = Handler(Looper.getMainLooper())
    private var serial = 0L
    private var worker: Thread? = null

    override fun onStartJob(params: JobParameters): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R || !BuildConfig.REMOTE_VARIANT) return false
        return startSupportedJob(params)
    }

    @RequiresApi(Build.VERSION_CODES.R)
    private fun startSupportedJob(params: JobParameters): Boolean {
        if (!IccBackgroundMonitor.allowed(this)) return false
        val current = ++serial
        worker = Thread({
            var generation: String? = null
            var observations: Map<String,String?>? = null
            try {
                val link = AgentLink(applicationContext)
                try {
                    val pc = link.activePc()?.takeIf { it.remote } ?: error("No paired remote")
                    generation = IccBackgroundMonitor.generation(this,pc)
                    if (generation != null) {
                        val response = link.request("GET","/api/push?view=icc")
                        val text = response.body.use { stream ->
                            check(response.code == 200)
                            val result = java.io.ByteArrayOutputStream()
                            val buffer = ByteArray(4096)
                            while (true) {
                                check(!Thread.currentThread().isInterrupted)
                                val n = stream.read(buffer)
                                if (n < 0) break
                                check(result.size() + n <= 1024 * 1024)
                                result.write(buffer,0,n)
                            }
                            result.toString("UTF-8")
                        }
                        observations = IccBackgroundSnapshot.read(JSONObject(text))
                    }
                } finally { link.close() }
            } catch (_: Exception) { /* unavailable observation is not a recovery */ }
            handler.post {
                if (current != serial) return@post
                worker = null
                try {
                    if (generation != null && observations != null) {
                        // Reload current pairing rather than trust the worker's old snapshot.
                        val link = AgentLink(applicationContext)
                        try {
                            val pc = link.activePc()
                            if (pc != null && IccBackgroundMonitor.generation(this,pc) == generation)
                                IccBackgroundMonitor.accept(this,generation!!,observations!!)
                        } finally { link.close() }
                    }
                } catch (_: Exception) { /* no notification on invalid state */ }
                finally { jobFinished(params,false) }
            }
        },"icc-background-monitor").apply { start() }
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        serial++
        worker?.interrupt(); worker = null
        return true
    }

    override fun onDestroy() {
        serial++
        worker?.interrupt(); worker = null
        super.onDestroy()
    }
}
