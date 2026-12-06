package com.comicgrader.app.resilience

import android.content.Context
import androidx.work.ListenableWorker
import androidx.work.WorkerFactory
import androidx.work.WorkerParameters
import com.comicgrader.app.BuildConfig
import com.comicgrader.app.auth.AppIdentity
import com.comicgrader.app.history.HistoryStore
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.upload.CaptureUploadUseCase
import com.comicgrader.app.upload.PendingUploadFileStore

/**
 * WO-H P1-1: the production WorkerFactory. Before this class existed, no
 * factory was registered anywhere, so WorkManager's DEFAULT factory tried to
 * reflectively instantiate [SubmissionWorker] through a zero-arg constructor,
 * found none (it takes engine + store parameters) and threw
 * NoSuchMethodException: queued submissions never ran at all.
 *
 * This factory resolves the worker's real constructor from application-scoped
 * singletons, so `WorkManager.getInstance(context)` enqueues actually run.
 */
class SubmissionWorkerFactory(
    private val engineFactory: (Context) -> SubmissionEngine =
        ProductionSubmissionGraph::engine,
) : WorkerFactory() {

    override fun createWorker(
        appContext: Context,
        workerClassName: String,
        workerParameters: WorkerParameters,
    ): ListenableWorker {
        if (workerClassName == com.comicgrader.app.retake.RetakeWorker::class.java.name) {
            return com.comicgrader.app.retake.RetakeWorker(appContext, workerParameters)
        }
        if (workerClassName == com.comicgrader.app.results.ReadyCheckWorker::class.java.name) {
            return com.comicgrader.app.results.ReadyCheckWorker(appContext, workerParameters)
        }
        require(workerClassName == SubmissionWorker::class.java.name) { "unknown worker $workerClassName" }
        // Named arguments keep the trailing lambda from binding to the WO-G
        // pendingStoreOverride parameter.
        return SubmissionWorker(
            appContext,
            workerParameters,
            engineFactory = engineFactory,
        )
    }
}

/**
 * The application-scoped dependency graph behind the production worker.
 * One instance of each store per process; every doWork() run reuses them so
 * DataStore instances are never duplicated across runs.
 */
object ProductionSubmissionGraph {

    fun uploadUseCase(context: Context): com.comicgrader.app.upload.UploadUseCase {
        val telemetry = com.comicgrader.app.telemetry.NetworkTelemetry.fromContext(context)
        return CaptureUploadUseCase.create(
                        captureStore = com.comicgrader.app.camera.StockCameraRequestStore(context.filesDir),
            baseUrl = BuildConfig.SERVER_BASE_URL,
            identityClient = NetworkModule.uploadHttp(
                AppIdentity.provider(context),
                AppIdentity.authenticator(context, BuildConfig.SERVER_BASE_URL),
                telemetry,
            ),
            telemetryStore = com.comicgrader.app.telemetry.TelemetryEventStore.fromContext(context),
            acquisitionTelemetry = com.comicgrader.app.telemetry.AcquisitionTelemetryRecorder(
                com.comicgrader.app.session.PreSubmissionScanStore.fromContext(context),
                com.comicgrader.app.telemetry.AcquisitionEventStore.fromContext(context),
            ),
        )
    }

    fun engine(context: Context): SubmissionEngine {
        val appContext = context.applicationContext
        return SubmissionEngine(
            recordStore = SubmissionRecordStore.fromContext(appContext),
            pendingStore = PendingSubmissionStore.fromContext(appContext),
            uploadUseCase = uploadUseCase(appContext),
            api = NetworkModule.api(
                BuildConfig.SERVER_BASE_URL,
                NetworkModule.okHttp(
                    AppIdentity.provider(appContext),
                    AppIdentity.authenticator(appContext, BuildConfig.SERVER_BASE_URL),
                    com.comicgrader.app.telemetry.NetworkTelemetry.fromContext(appContext),
                ),
            ),
            uploadFileStore = PendingUploadFileStore.fromContext(appContext),
            history = HistoryStore.fromContext(appContext),
        )
    }
}
