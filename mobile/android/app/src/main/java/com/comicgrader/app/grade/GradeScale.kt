package com.comicgrader.app.grade

import androidx.compose.runtime.staticCompositionLocalOf
import com.comicgrader.app.network.GradeScaleApi
import com.comicgrader.app.network.GradeScaleResponse
import com.comicgrader.app.network.GradeScaleRung
import com.comicgrader.app.network.comicGraderJson
import java.io.File
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * The grade scale as served by the node. Nothing about the ladder or its labels is compiled in
 * (mobile/CLAUDE.md): until the scale has been fetched (or read from the last cached copy) the
 * apps print the number alone and no label.
 */
class GradeScale(rungs: List<GradeScaleRung>) {
    private val ordered = rungs.sortedByDescending { it.grade }

    val isEmpty: Boolean get() = ordered.isEmpty()

    /**
     * The rung for [grade]: the highest rung at or below it. The node only produces grades on the ladder,
     * so this is an exact match for served grades; a hand-adjusted grade between rungs takes the rung below.
     * Null when the scale is empty or the grade is under the lowest rung.
     */
    fun labelFor(grade: Double): GradeScaleRung? =
        ordered.firstOrNull { grade >= it.grade - EPSILON }

    private companion object {
        const val EPSILON = 1e-9
    }
}

/** The scale for the current screen; null until it has been fetched or loaded from the cache. */
val LocalGradeScale = staticCompositionLocalOf<GradeScale?> { null }

/**
 * Fetches the scale and keeps the last good copy on disk so the labels also show offline.
 * A failed fetch never throws and never clears what is already known.
 */
class GradeScaleRepository(
    private val api: GradeScaleApi,
    private val cacheFile: File? = null,
) {
    private val _scale = MutableStateFlow(readCache())
    val scale: StateFlow<GradeScale?> = _scale.asStateFlow()

    suspend fun refresh() {
        try {
            val response = api.gradeScale()
            if (response.rungs.isEmpty()) return
            _scale.value = GradeScale(response.rungs)
            writeCache(response)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // Keep the cached or previous scale; labels simply stay as they were.
        }
    }

    private fun readCache(): GradeScale? = runCatching {
        val file = cacheFile?.takeIf { it.isFile } ?: return null
        comicGraderJson.decodeFromString<GradeScaleResponse>(file.readText())
            .rungs.takeIf { it.isNotEmpty() }?.let(::GradeScale)
    }.getOrNull()

    private fun writeCache(response: GradeScaleResponse) {
        runCatching {
            cacheFile?.let {
                it.parentFile?.mkdirs()
                it.writeText(comicGraderJson.encodeToString(GradeScaleResponse.serializer(), response))
            }
        }
    }
}
