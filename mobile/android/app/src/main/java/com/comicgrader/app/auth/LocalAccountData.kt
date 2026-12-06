package com.comicgrader.app.auth

import android.app.Activity
import android.content.Context
import android.content.Intent
import java.io.File

/**
 * What the phone keeps for the signed-in account (alpha plan M4.1). Deleting the account removes it, so a
 * deleted account leaves nothing behind. Signing out keeps it (Robert, 13 Nov: "Keep the data on sign-out"),
 * but it belongs to one account at a time: [claimFor] clears it first when a different account signs in.
 *
 * Everything in the app's files folder goes except the device's own settings ([KEEP], [KEEP_DATASTORES]):
 * theme, collection sort, the install id and the served grade scale. A list of what to keep, rather than of
 * what to remove, because older builds left folders no current code names (seen on Robert's Pixel, 13 Nov).
 * The cache folder and the synced collection's database go too.
 *
 * DataStores cache their contents in the running process, so after [wipe] the app is restarted
 * ([restartApp]) rather than recreated.
 */
class LocalAccountData(
    private val filesDir: File,
    private val deleteDatabase: (String) -> Boolean,
    private val cancelWork: () -> Unit,
    private val cacheDir: File? = null,
) {
    private val ownerFile = File(filesDir, OWNER)

    /**
     * Called after a sign-in with the account's subject. The first account to sign in on the phone keeps what
     * is there; the same account keeps its data; a different account clears the previous one's data first.
     * Returns true when it cleared, so the app restarts with nothing of the old account in memory.
     */
    fun claimFor(subject: String): Boolean {
        val previous = runCatching { ownerFile.readText().trim() }.getOrNull()?.takeIf { it.isNotEmpty() }
        val cleared = previous != null && previous != subject
        if (cleared) wipe()
        filesDir.mkdirs()
        ownerFile.writeText(subject)
        return cleared
    }

    /** At start, signed in as [subject]: records it when no account is recorded (a phone signed in before the guard). */
    fun adopt(subject: String) {
        if (ownerFile.exists()) return
        filesDir.mkdirs()
        ownerFile.writeText(subject)
    }

    /** Removes the account's files, folders and databases; returns how many it removed. */
    fun wipe(): Int {
        cancelWork()
        var removed = 0
        filesDir.listFiles().orEmpty().filter { it.name !in KEEP }.forEach { if (it.deleteRecursively()) removed++ }
        File(filesDir, "datastore").listFiles().orEmpty().filter { it.name !in KEEP_DATASTORES }
            .forEach { if (it.deleteRecursively()) removed++ }
        cacheDir?.listFiles().orEmpty().forEach { if (it.deleteRecursively()) removed++ }
        for (name in DATABASES) if (deleteDatabase(name)) removed++
        return removed
    }

    companion object {
        /** The device's own files: settings, the served grade scale, Android's profile marker. */
        val KEEP = setOf("datastore", "grade_scale.json", "profileInstalled")

        /** The device's own DataStores: theme, collection sort, and the install id. */
        val KEEP_DATASTORES = setOf("theme.preferences_pb", "collection_sort.preferences_pb", "identity.preferences_pb")

        /** Names the account whose data the phone holds (its subject); goes with the data. */
        const val OWNER = "account_owner"

        /** The synced copy of the server collection (SyncedCollectionDb). */
        val DATABASES = listOf("collection_cache.db")

        fun forContext(context: Context) = LocalAccountData(
            context.filesDir, context::deleteDatabase,
            cancelWork = { androidx.work.WorkManager.getInstance(context).cancelAllWork() },
            cacheDir = context.cacheDir,
        )

        /** The one-time message the sign-in screen shows after a restart, for example that the account was deleted. */
        const val NOTICE_EXTRA = "com.comicgrader.app.ACCOUNT_NOTICE"

        /** Starts the app again in a new process, so no in-memory copy of the old account survives. */
        fun restartApp(activity: Activity, notice: String? = null) {
            val launch = activity.packageManager.getLaunchIntentForPackage(activity.packageName) ?: return activity.recreate()
            if (notice != null) launch.putExtra(NOTICE_EXTRA, notice)
            activity.startActivity(launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK))
            activity.finishAffinity()
            Runtime.getRuntime().exit(0)
        }
    }
}
