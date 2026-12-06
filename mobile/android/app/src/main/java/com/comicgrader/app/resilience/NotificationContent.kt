package com.comicgrader.app.resilience

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.os.Build

/**
 * Notification plumbing for the submission foreground service and the
 * "grade ready" outcome. POST_NOTIFICATIONS is a runtime permission on 13+
 * (see NotificationPermissionStateMachine); posting without it is silently
 * dropped by the OS, which is acceptable because the gate never blocks the
 * underlying work.
 */
object NotificationContent {

    const val CHANNEL_ID = "submission_status"

    fun ensureChannel(context: Context) {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Submissions", NotificationManager.IMPORTANCE_LOW),
        )
    }

    fun statusNotification(context: Context): Notification {
        ensureChannel(context)
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(context, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(context)
        }
        return builder
            .setContentTitle("Uploading scan")
            .setContentText("Your scan will finish submitting on its own.")
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setOngoing(true)
            .build()
    }
}
