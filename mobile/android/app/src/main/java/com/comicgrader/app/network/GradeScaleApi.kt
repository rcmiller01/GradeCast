package com.comicgrader.app.network

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import retrofit2.http.GET

/**
 * The served grade scale (canonical /grading-pipeline surface). A separate interface on purpose:
 * it is best-effort display data, so it must not join the all-or-nothing capture config bootstrap.
 */
interface GradeScaleApi {
    @GET("grading-pipeline/grade-scale")
    suspend fun gradeScale(): GradeScaleResponse
}

@Serializable
data class GradeScaleRung(
    val grade: Double,
    @SerialName("grade_str") val gradeStr: String,
    /** Full name, e.g. "Near Mint/Mint". */
    val label: String,
    /** Short code for the pill, e.g. "NM/M". */
    val short: String,
)

@Serializable
data class GradeScaleResponse(
    val version: Int,
    val rungs: List<GradeScaleRung>,
)
