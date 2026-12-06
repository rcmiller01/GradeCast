package com.comicgrader.app.resilience

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.work.Data
import androidx.work.testing.TestListenableWorkerBuilder
import com.comicgrader.app.ComicGraderApp
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Construction-only check for the production app's worker-factory registration.
 * It never calls doWork, so ProductionSubmissionGraph, upload transport, and
 * generated input paths cannot be consumed.
 */
@RunWith(AndroidJUnit4::class)
class ProductionWorkerConstructionInstrumentedTest {

    @Test
    fun configuredFactoryConstructsSubmissionWorkerWithoutRequestingEngine() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val app = context.applicationContext as ComicGraderApp
        val configuredFactory = app.workManagerConfiguration.workerFactory
        assertTrue(configuredFactory is SubmissionWorkerFactory)
        val configuredWorker = TestListenableWorkerBuilder<SubmissionWorker>(context)
            .setWorkerFactory(configuredFactory)
            .setInputData(
                Data.Builder()
                    .putString(SubmissionWorker.KEY_RECORD_NAME, "synthetic-configured-construction")
                    .putString(SubmissionWorker.KEY_COMIC_ID, "synthetic-configured-construction")
                    .build(),
            )
            .build()
        assertEquals(SubmissionWorker::class.java, configuredWorker::class.java)

        var engineRequested = false
        val explicitFactory = SubmissionWorkerFactory {
            engineRequested = true
            error("engine must not be requested during construction")
        }
        val worker = TestListenableWorkerBuilder<SubmissionWorker>(context)
            // Explicitly supply the factory: passing this test cannot be a
            // TestListenableWorkerBuilder default-factory fallback.
            .setWorkerFactory(explicitFactory)
            .setInputData(
                Data.Builder()
                    .putString(SubmissionWorker.KEY_RECORD_NAME, "synthetic-construction")
                    .putString(SubmissionWorker.KEY_COMIC_ID, "synthetic-construction")
                    .build(),
            )
            .build()

        assertEquals(SubmissionWorker::class.java, worker::class.java)
        assertFalse("construction must not invoke ProductionSubmissionGraph/doWork", engineRequested)
    }
}
