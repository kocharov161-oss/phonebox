package net.oxog.phonebox.deskpanel

import android.Manifest
import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.annotation.RequiresApi

/** Generic device-local notice only; no task text, node, key or actionable approval. */
@RequiresApi(Build.VERSION_CODES.R)
internal object IccSessionNotification {
    private const val CHANNEL = "icc-session-events-v1"
    private const val ID = 0x494343
    private const val PERMISSION_REQUEST = 8407

    fun allowed(activity: Activity): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            return false
        val manager = activity.getSystemService(NotificationManager::class.java)
        return manager.areNotificationsEnabled() &&
            manager.getNotificationChannel(CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE
    }

    fun requestPermission(activity: Activity) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            activity.requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS),PERMISSION_REQUEST)
    }

    fun post(activity: Activity, count: Int) {
        if (count <= 0 || !allowed(activity)) return
        // Explicit check at the notification call site, including Android 13.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            return
        val manager = activity.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL,"ICC · События",NotificationManager.IMPORTANCE_DEFAULT))
        val intent = Intent(activity,MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        val open = PendingIntent.getActivity(activity,ID,intent,PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notice = Notification.Builder(activity,CHANNEL)
            .setSmallIcon(android.R.drawable.stat_notify_more)
            .setContentTitle("ICC · Новые события")
            .setContentText("Откройте центр событий ICC.")
            .setContentIntent(open).setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_SECRET)
            .setCategory(Notification.CATEGORY_STATUS)
            .build()
        manager.notify(ID,notice)
    }

    fun clear(activity: Activity) {
        activity.getSystemService(NotificationManager::class.java).cancel(ID)
    }
}
