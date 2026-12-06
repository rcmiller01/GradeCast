package com.comicgrader.app

import android.app.Application
import androidx.work.Configuration
import com.comicgrader.app.resilience.SubmissionWorkerFactory

/**
 * WO-H P1-1: the Application is a Configuration.Provider so WorkManager is
 * initialized ON DEMAND with the production [SubmissionWorkerFactory].
 * Without this, WorkManager fell back to its default factory, which tried a
 * zero-arg SubmissionWorker constructor that does not exist and threw
 * NoSuchMethodException for every enqueue.
 */
class ComicGraderApp : Application(), Configuration.Provider {

    override val workManagerConfiguration: Configuration
        get() = Configuration.Builder()
            .setWorkerFactory(SubmissionWorkerFactory())
            .build()
}
