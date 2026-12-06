package com.comicgrader.app.retake

import android.content.Context
import android.util.AtomicFile
import com.comicgrader.app.jobs.CaptureFileEvidence
import com.comicgrader.app.network.comicGraderJson
import java.io.File
import java.io.FileOutputStream
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString

/** Isolated durable ownership ledger. It never reads or writes the ordinary scan ledger. */
class RetakePlanStore private constructor(private val root: File, private val currentOwnerId: String) {
    @Serializable data class LocalAsset(val slot: String, val path: String, val sha256: String, val byteSize: Long, val replacement: Boolean)
    @Serializable data class Record(
        val plan: RetakePlanWire,
        val ownerId: String,
        val captureSlotPlan: com.comicgrader.app.network.SlotPlan,
        val assets: Map<String, LocalAsset>,
        val acceptedReplacementSlots: Set<String> = emptySet(),
        val acknowledgedWarnings: Map<String, com.comicgrader.app.jobs.WarningAcknowledgment> = emptyMap(),
        val replacementWarningPolicies: Map<String, String> = emptyMap(),
        val completionJobId: String? = null,
        val schemaVersion: Int = 1,
    )

    fun save(record: Record) {
        validate(record)
        root.mkdirs()
        val atomic = AtomicFile(file(record.plan.planId))
        var out: FileOutputStream? = null
        try {
            out = atomic.startWrite()
            out.write(comicGraderJson.encodeToString(record).encodeToByteArray())
            out.fd.sync()
            atomic.finishWrite(out)
            out = null
        } catch (e: Exception) {
            out?.let(atomic::failWrite)
            throw e
        }
    }

    fun load(planId: String): Record? {
        require(SAFE_PLAN.matches(planId))
        val target = file(planId)
        if (!target.exists() && !File(target.path + ".bak").exists()) return null
        return comicGraderJson.decodeFromString<Record>(AtomicFile(target).openRead().bufferedReader().use { it.readText() }).also(::validate)
    }

    fun captureDir(planId: String): File = File(root, "assets/$planId").also { require(it.mkdirs() || it.isDirectory) }

    private fun validate(record: Record) {
        require(record.schemaVersion == 1 && SAFE_PLAN.matches(record.plan.planId))
        require(record.ownerId == currentOwnerId) { "retake belongs to another signed-in account" }
        require(record.plan.selectedSlots.containsAll(record.plan.requiredBlockSlots))
        require(record.assets.keys.all { it in record.captureSlotPlan.slots.map { slot -> slot.id } })
        record.assets.forEach { (slot, asset) ->
            require(slot == asset.slot)
            val assetFile = File(asset.path).canonicalFile
            require(assetFile.toPath().startsWith(File(root, "assets/${record.plan.planId}").canonicalFile.toPath())) {
                "retake asset is outside its isolated plan directory"
            }
            val actual = CaptureFileEvidence.forPath(asset.path)
            require(actual.exists && actual.sizeBytes == asset.byteSize && actual.sha256 == asset.sha256)
            if (asset.replacement) require(slot in record.plan.selectedSlots)
        }
        require(record.acceptedReplacementSlots.all { it in record.plan.selectedSlots && record.assets[it]?.replacement == true })
    }

    private fun file(planId: String) = File(root, "$planId.json")
    companion object {
        private val SAFE_PLAN = Regex("^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
        fun fromContext(context: Context) = RetakePlanStore(File(context.filesDir, "retake_plans_v1"), com.comicgrader.app.auth.AppIdentity.provider(context).userId())
        fun fromDirectory(root: File, ownerId: String = "test-owner") = RetakePlanStore(root, ownerId)
    }
}
