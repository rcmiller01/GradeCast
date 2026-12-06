package com.comicgrader.app.results

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.comicgrader.app.BuildConfig
import com.comicgrader.app.MainActivity
import com.comicgrader.app.auth.AppIdentity
import com.comicgrader.app.network.NetworkModule
import java.io.File
import java.util.concurrent.TimeUnit

/**
 * "Grade ready" on Android (alpha plan M4.4, gap G17): the owner learns a comic is ready for its audit, or
 * could not be assessed, whether the app is open, in the background or closed. The server also emails
 * (M2.3). There is no push service yet (FCM needs a Firebase project); instead a check runs every 15 minutes
 * while a comic is being assessed, plus once straight after an upload and at app start, and stops itself
 * when nothing is left waiting. Posting needs the notification permission on Android 13 and later, which is
 * asked for in context, at the first submission; without it the check still runs and posts nothing.
 */
object ReadyCheck {
    const val NOW = "grade-ready-check-now"
    const val EVERY = "grade-ready-check"
    const val CHANNEL_ID = "grade_ready"

    /** Intent extra naming the comic whose result a tapped notification opens. */
    const val OPEN_RESULT = "com.comicgrader.app.OPEN_RESULT"

    private val online = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    /** Looks once now and keeps looking every 15 minutes until nothing is waiting. */
    fun start(context: Context) {
        val work = WorkManager.getInstance(context)
        work.enqueueUniqueWork(NOW, ExistingWorkPolicy.REPLACE,
            OneTimeWorkRequestBuilder<ReadyCheckWorker>().setConstraints(online).build())
        work.enqueueUniquePeriodicWork(EVERY, ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<ReadyCheckWorker>(15, TimeUnit.MINUTES).setConstraints(online).build())
    }

    fun watch(context: Context) = ReadyWatch(File(context.filesDir, ReadyWatch.FILE_NAME))

    /** Posts one notification per comic; tapping it opens that comic's result. */
    fun post(context: Context, news: List<ReadyNews>) {
        if (news.isEmpty()) return
        val manager = NotificationManagerCompat.from(context)
        if (!manager.areNotificationsEnabled()) return
        val system = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        system.createNotificationChannel(NotificationChannel(CHANNEL_ID, "Comic ready", NotificationManager.IMPORTANCE_DEFAULT))
        for (item in news) {
            val open = Intent(context, MainActivity::class.java)
                .putExtra(OPEN_RESULT, item.submissionId)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK)
            val tap = PendingIntent.getActivity(context, item.submissionId.hashCode(), open,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            val notification = NotificationCompat.Builder(context, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_download_done)
                .setContentTitle(item.title)
                .setContentText(item.text)
                .setContentIntent(tap)
                .setAutoCancel(true)
                .build()
            try {
                manager.notify(item.submissionId.hashCode(), notification)
            } catch (_: SecurityException) {
                return                                   // the permission was taken away in between
            }
        }
    }
}

class ReadyCheckWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val context = applicationContext
        val client = ResultClient(
            BuildConfig.SERVER_BASE_URL,
            NetworkModule.okHttp(
                AppIdentity.provider(context),
                AppIdentity.authenticator(context, BuildConfig.SERVER_BASE_URL),
                com.comicgrader.app.telemetry.NetworkTelemetry.fromContext(context),
            ),
        )
        val watch = ReadyCheck.watch(context)
        val page = try {
            client.history()
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (_: Exception) {
            return Result.success()          // the next check tries again; no retries stacked on WorkManager's own
        }
        ReadyCheck.post(context, watch.update(page))
        if (!watch.waiting()) WorkManager.getInstance(context).cancelUniqueWork(ReadyCheck.EVERY)
        return Result.success()
    }
}
