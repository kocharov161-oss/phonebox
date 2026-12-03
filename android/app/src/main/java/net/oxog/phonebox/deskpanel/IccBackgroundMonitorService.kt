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
        context.getSystemService(NotificationManager::class.java).cancel(JOB+1)
    }

    internal fun generation(context: Context, pc: AgentLink.Pc): String? =
        if (BuildConfig.REMOTE_VARIANT && pc.remote && prefs(context).getString("binding",null) == binding(pc))
            prefs(context).getString("generation",null) else null

    internal data class Enrollment(val revision: String,val token: String,val after: Long?)
    fun enrollNotice(context: Context, pc: AgentLink.Pc, token: String): Boolean {
        if (!enabled(context,pc) || !allowed(context) || !IccNoticeCredential.valid(token)) return false
        return runCatching {
            val p = prefs(context)
            val revision = UUID.randomUUID().toString()
            val sealed = IccNoticeCredential.seal(token,binding(pc)+":"+revision)
            p.edit().putString("notice_revision",revision).putString("notice_credential",sealed)
                .remove("notice_cursor").commit()
        }.getOrDefault(false)
    }

    fun clearNotice(context: Context) {
        prefs(context).edit().remove("notice_revision").remove("notice_credential").remove("notice_cursor").commit()
        context.getSystemService(NotificationManager::class.java).cancel(JOB+1)
    }

    fun hasNotice(context: Context, pc: AgentLink.Pc): Boolean =
        enabled(context,pc) && prefs(context).getString("notice_revision",null) != null

    internal fun notice(context: Context, pc: AgentLink.Pc): Enrollment? {
        if (generation(context,pc) == null) return null
        val p = prefs(context)
        val revision = p.getString("notice_revision",null) ?: return null
        val sealed = p.getString("notice_credential",null) ?: return null
        return runCatching {
            val token = IccNoticeCredential.open(sealed,binding(pc)+":"+revision)
            val after = if (p.contains("notice_cursor")) p.getLong("notice_cursor",0) else null
            Enrollment(revision,token,after)
        }.getOrNull()
    }

    internal fun acceptNotice(context: Context, generation: String, revision: String, value: IccNoticeReply.Value?, denied: Boolean) {
        val p = prefs(context)
        if (p.getString("generation",null) != generation || p.getString("notice_revision",null) != revision) return
        if (denied) { clearNotice(context); return }
        if (value == null || !allowed(context)) return
        if (!p.edit().putLong("notice_cursor",value.cursor).commit() || value.count == 0) return
        post(context,JOB+1,"ICC · Новые события Codex","Откройте ICC и войдите как оператор.")
    }

    internal fun accept(context: Context, generation: String, observations: Map<String,String?>) {
        val p = prefs(context)
        if (p.getString("generation",null) != generation || !allowed(context)) return
        val previous = IccBackgroundSnapshot.restore(p.getString("states","{}") ?: "{}")
        val delta = IccBackgroundSnapshot.advance(previous,observations)
        if (!p.edit().putString("states",JSONObject(delta.states).toString()).commit()) return
        if (delta.newFaults == 0) return
        post(context,JOB,"ICC · Новое предупреждение","Откройте ICC для проверки инфраструктуры.")
    }

    private fun post(context: Context, notificationId: Int, title: String, message: String) {
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL,"ICC · Фоновый мониторинг",NotificationManager.IMPORTANCE_DEFAULT))
        val intent = Intent(context,MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        val open = PendingIntent.getActivity(context,notificationId,intent,PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notice = Notification.Builder(context,CHANNEL)
            .setSmallIcon(android.R.drawable.stat_notify_more)
            .setContentTitle(title)
            .setContentText(message)
            .setContentIntent(open).setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_SECRET)
            .setCategory(Notification.CATEGORY_STATUS).build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        manager.notify(notificationId,notice)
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
            var revision: String? = null
            var noticeValue: IccNoticeReply.Value? = null
            var denied = false
            try {
                val link = AgentLink(applicationContext)
                try {
                    val pc = link.activePc()?.takeIf { it.remote } ?: error("No paired remote")
                    generation = IccBackgroundMonitor.generation(this,pc)
                    if (generation != null) {
                        runCatching {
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
                        val enrollment = IccBackgroundMonitor.notice(this,pc)
                        if (enrollment != null && !Thread.currentThread().isInterrupted) {
                            revision = enrollment.revision
                            runCatching {
                                val body = JSONObject().put("token",enrollment.token)
                                    .put("after",enrollment.after ?: JSONObject.NULL).toString().toByteArray(Charsets.UTF_8)
                                val response = link.iccNoticePoll(pc,body)
                                response.body.use { stream ->
                                    denied = response.code == 403
                                    if (response.code == 200) {
                                        val result = java.io.ByteArrayOutputStream()
                                        val buf = ByteArray(256)
                                        while (true) {
                                            val n = stream.read(buf)
                                            if (n < 0) break
                                            check(result.size()+n <= 1024)
                                            result.write(buf,0,n)
                                        }
                                        noticeValue = IccNoticeReply.parse(result.toString("UTF-8"),enrollment.after)
                                    }
                                }
                            }
                        }
                    }
                } finally { link.close() }
            } catch (_: Exception) { /* unavailable observation is not a recovery */ }
            handler.post {
                if (current != serial) return@post
                worker = null
                try {
                    if (generation != null) {
                        // Reload current pairing rather than trust the worker's old snapshot.
                        val link = AgentLink(applicationContext)
                        try {
                            val pc = link.activePc()
                            if (pc != null && IccBackgroundMonitor.generation(this,pc) == generation) {
                                observations?.let { IccBackgroundMonitor.accept(this,generation!!,it) }
                                revision?.let { IccBackgroundMonitor.acceptNotice(this,generation!!,it,noticeValue,denied) }
                            }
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
