package com.comicgrader.app.retake

import android.content.Context
import androidx.work.*
import com.comicgrader.app.jobs.CaptureFileEvidence
import com.comicgrader.app.network.CaptureIntakeApi
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.TimeUnit

class RetakeCoordinator(
    private val context: Context, private val api: CaptureIntakeApi, private val store: RetakePlanStore,
    private val guideCatalog: () -> com.comicgrader.app.network.GuideStringsCatalog? = { null },
) {
    suspend fun begin(plan: RetakePlanWire, selectedWarnings: Set<String>): RetakePlanStore.Record {
        require(selectedWarnings.all { it in plan.warningSlots })
        store.load(plan.planId)?.let { existing ->
            require(existing.plan.submissionId == plan.submissionId && existing.plan.sourceJobId == plan.sourceJobId)
            return existing
        }
        val started = if (plan.status == "started") plan else
            api.beginRetake(plan.submissionId, BeginRetakeWire(plan.sourceJobId, selectedWarnings.sorted()))
        require(started.planId == plan.planId && started.status == "started")
        require(started.selectedSlots.containsAll(started.requiredBlockSlots))
        val dir = store.captureDir(started.planId)
        val assets = linkedMapOf<String, RetakePlanStore.LocalAsset>()
        for (slot in started.keptSlots) {
            val source = started.currentAssets.single { it.slot == slot }
            val target = File(dir, "kept_${source.assetId}.jpg")
            val temp = File(dir, target.name + ".part")
            api.captureAsset(started.submissionId, source.assetId).use { body ->
                FileOutputStream(temp).use { out -> body.byteStream().copyTo(out); out.fd.sync() }
            }
            val evidence = CaptureFileEvidence.forPath(temp.absolutePath)
            require(evidence.exists && evidence.sizeBytes == source.byteSize && evidence.sha256 == source.sha256) {
                "retained asset did not match server evidence"
            }
            require(temp.renameTo(target)) { "could not finalize retained asset copy" }
            assets[slot] = RetakePlanStore.LocalAsset(slot, target.absolutePath, source.sha256, source.byteSize, false)
        }
        val ownerId = com.comicgrader.app.auth.AppIdentity.provider(context).userId()
        val record = RetakePlanStore.Record(started, ownerId, started.slotPlan.hydrated(guideCatalog()), assets)
        seedCaptureSession(record)
        return record.also(store::save)
    }

    fun acceptReplacement(planId: String, slot: String, file: File): RetakePlanStore.Record {
        val prior = requireNotNull(store.load(planId))
        require(slot in prior.plan.selectedSlots)
        val evidence = CaptureFileEvidence.forPath(file.absolutePath)
        val byteSize = requireNotNull(evidence.sizeBytes)
        require(evidence.exists && byteSize > 0 && !evidence.sha256.isNullOrBlank())
        val local = RetakePlanStore.LocalAsset(slot, file.absolutePath, requireNotNull(evidence.sha256), byteSize, true)
        return prior.copy(
            assets = prior.assets + (slot to local),
            acceptedReplacementSlots = prior.acceptedReplacementSlots + slot,
            replacementWarningPolicies = prior.replacementWarningPolicies - slot,
        )
            .also(store::save)
    }

    fun acknowledgeWarning(planId: String, slot: String): RetakePlanStore.Record {
        val prior = requireNotNull(store.load(planId))
        require(slot in prior.plan.warningSlots && slot !in prior.plan.selectedSlots)
        val issue = prior.plan.issues.single { it.slot == slot && it.verdict == "warn" }
        val acknowledgment = com.comicgrader.app.jobs.WarningAcknowledgment(issue.sha256, prior.plan.currentPolicyVersion)
        return prior.copy(acknowledgedWarnings = prior.acknowledgedWarnings + (slot to acknowledgment)).also(store::save)
    }

    fun recordReplacementWarning(planId: String, slot: String, policyVersion: String): RetakePlanStore.Record {
        val prior = requireNotNull(store.load(planId))
        require(slot in prior.plan.selectedSlots)
        return prior.copy(replacementWarningPolicies = prior.replacementWarningPolicies + (slot to policyVersion)).also(store::save)
    }

    fun captureStore(planId: String) = com.comicgrader.app.session.PreSubmissionScanStore.fromDirectoryUsingAndroidAtomicFile(
        store.captureDir(planId), File(store.captureDir(planId), "capture_ledger"),
    )

    private fun seedCaptureSession(record: RetakePlanStore.Record) {
        val plan = record.captureSlotPlan.copy(slots = record.captureSlotPlan.slots.map {
            it.copy(requiredForCapture = it.id in record.plan.selectedSlots, requiredForFinalization = it.id in record.plan.selectedSlots)
        })
        val captureStore = captureStore(record.plan.planId)
        if (captureStore.restoreEditable() is com.comicgrader.app.session.PreSubmissionScanStore.RestoreResult.Restored) return
        val first = record.plan.selectedSlots.minByOrNull { id -> plan.slots.single { it.id == id }.order } ?: error("retake has no selected slots")
        val started = captureStore.start(plan, first)
        captureStore.checkpoint(started.recordName, plan, plan, first, plan.slots.map { slot ->
            val asset = record.assets[slot.id]
            com.comicgrader.app.session.PreSubmissionScanStore.PersistedSlot(
                slot.id,
                if (slot.id in record.plan.selectedSlots) com.comicgrader.app.session.SlotCaptureState.Empty else com.comicgrader.app.session.SlotCaptureState.Accepted,
                attemptOrdinal = if (asset == null) 0 else 1,
                evidence = asset?.let { com.comicgrader.app.jobs.CaptureFileEvidence.forPath(it.path) },
            )
        }, com.comicgrader.app.session.PreSubmissionScanStore.Lifecycle.CAPTURING)
    }

    fun enqueueCompletion(planId: String) {
        val record = requireNotNull(store.load(planId))
        require(record.acceptedReplacementSlots.containsAll(record.plan.selectedSlots)) { "all selected retakes must be accepted" }
        val request = OneTimeWorkRequestBuilder<RetakeWorker>()
            .setInputData(workDataOf(RetakeWorker.KEY_PLAN_ID to planId))
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 10, TimeUnit.SECONDS).build()
        WorkManager.getInstance(context).enqueueUniqueWork(RetakeWorker.uniqueName(planId), ExistingWorkPolicy.KEEP, request)
    }
}
