package com.comicgrader.app.grade

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.network.GradeScaleApi
import com.comicgrader.app.network.GradeScaleResponse
import com.comicgrader.app.network.GradeScaleRung
import com.comicgrader.app.ui.components.GradeBadge
import com.comicgrader.app.ui.components.GradeSource
import com.comicgrader.app.ui.theme.ComicGraderTheme
import com.comicgrader.app.ui.theme.ThemePreference
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.runBlocking
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

private fun rung(grade: Double, label: String, short: String) =
    GradeScaleRung(grade, "%.1f".format(grade), label, short)

private val RUNGS = listOf(
    rung(10.0, "Gem Mint", "GM"), rung(9.8, "Near Mint/Mint", "NM/M"), rung(9.4, "Near Mint", "NM"),
    rung(7.5, "Very Fine-", "VF-"), rung(6.0, "Fine", "FN"), rung(0.5, "Poor", "PR"),
)

class GradeScaleLookupTest {
    private val scale = GradeScale(RUNGS.shuffled())

    @Test
    fun servedGradesMatchTheirRungExactly() {
        assertEquals("NM/M", scale.labelFor(9.8)?.short)
        assertEquals("Very Fine-", scale.labelFor(7.5)?.label)
        assertEquals("PR", scale.labelFor(0.5)?.short)
    }

    @Test
    fun aGradeBetweenRungsTakesTheRungBelow() {
        assertEquals("FN", scale.labelFor(6.5)?.short)
        assertEquals("NM", scale.labelFor(9.6)?.short)
    }

    @Test
    fun belowTheLowestRungOrAnEmptyScaleGivesNoLabel() {
        assertNull(scale.labelFor(0.2))
        assertNull(GradeScale(emptyList()).labelFor(9.0))
        assertTrue(GradeScale(emptyList()).isEmpty)
    }
}

class GradeScaleRepositoryTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val ok = GradeScaleResponse(version = 1, rungs = RUNGS)
    private fun api(block: suspend () -> GradeScaleResponse) = object : GradeScaleApi {
        override suspend fun gradeScale() = block()
    }

    @Test
    fun startsEmptyWithNoCacheAndNeverInventsALabel() {
        val repo = GradeScaleRepository(api { error("offline") }, tmp.root.resolve("g.json"))
        assertNull(repo.scale.value)
    }

    @Test
    fun refreshServesTheScaleAndCachesItForOffline() = runBlocking {
        val file = tmp.root.resolve("g.json")
        val first = GradeScaleRepository(api { ok }, file)
        first.refresh()
        assertEquals("NM/M", assertNotNull(first.scale.value).labelFor(9.8)?.short)
        // A new process with no network still has the labels.
        val offline = GradeScaleRepository(api { error("offline") }, file)
        assertEquals("NM/M", assertNotNull(offline.scale.value).labelFor(9.8)?.short)
        offline.refresh()
        assertEquals("NM/M", offline.scale.value?.labelFor(9.8)?.short, "a failed refresh keeps the cached scale")
    }

    @Test
    fun anEmptyOrBrokenResponseNeverReplacesAGoodScale() = runBlocking {
        val file = tmp.root.resolve("g.json")
        val repo = GradeScaleRepository(api { ok }, file)
        repo.refresh()
        GradeScaleRepository(api { GradeScaleResponse(1, emptyList()) }, file).also { it.refresh() }
        assertEquals("NM/M", GradeScaleRepository(api { error("x") }, file).scale.value?.labelFor(9.8)?.short)
    }

    @Test
    fun aCorruptCacheFileIsIgnored() {
        val file = tmp.root.resolve("g.json").apply { writeText("{not json") }
        assertNull(GradeScaleRepository(api { error("x") }, file).scale.value)
    }

    @Test
    fun theWireFormatMatchesTheNodeResponse() {
        val text = """{"version":1,"rungs":[{"grade":9.8,"grade_str":"9.8","label":"Near Mint/Mint","short":"NM/M"}]}"""
        val parsed = com.comicgrader.app.network.comicGraderJson.decodeFromString(GradeScaleResponse.serializer(), text)
        assertEquals(GradeScaleRung(9.8, "9.8", "Near Mint/Mint", "NM/M"), parsed.rungs.single())
    }
}

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class GradePillLabelTest {
    @get:Rule
    val rule = createComposeRule()

    @Test
    fun withTheServedScaleTheShortCodeSitsBesideTheNumberAndTheFullNameIsSpoken() {
        rule.setContent {
            ComicGraderTheme(themePreference = ThemePreference.DARK, gradeScale = GradeScale(RUNGS)) {
                GradeBadge(grade = 9.8, source = GradeSource.HUMAN)
            }
        }
        rule.onNodeWithText("9.8").assertIsDisplayed()
        rule.onNodeWithText("NM/M").assertIsDisplayed()
        rule.onNodeWithContentDescription("9.8, Near Mint/Mint").assertExists()
    }

    @Test
    fun anAiGradeShowsBothTheShortCodeAndTheAiTag() {
        rule.setContent {
            ComicGraderTheme(themePreference = ThemePreference.DARK, gradeScale = GradeScale(RUNGS)) {
                GradeBadge(grade = 7.5, source = GradeSource.AI)
            }
        }
        rule.onNodeWithText("VF-").assertIsDisplayed()
        rule.onNodeWithText("AI").assertIsDisplayed()
        rule.onNodeWithContentDescription("AI 7.5, Very Fine-").assertExists()
    }

    @Test
    fun withoutAScaleThePillPrintsTheNumberAloneAndInventsNothing() {
        rule.setContent {
            ComicGraderTheme(themePreference = ThemePreference.DARK) { GradeBadge(grade = 9.8, source = GradeSource.HUMAN) }
        }
        rule.onNodeWithText("9.8").assertIsDisplayed()
        assertEquals(0, rule.onAllNodes(hasText("NM/M")).fetchSemanticsNodes().size)
        rule.onNodeWithContentDescription("9.8").assertExists()
    }

    @Test
    fun rawAndBlockedScansNeverGetALabel() {
        rule.setContent {
            ComicGraderTheme(themePreference = ThemePreference.DARK, gradeScale = GradeScale(RUNGS)) {
                androidx.compose.foundation.layout.Column {
                    GradeBadge(grade = 9.8, source = GradeSource.RAW)
                    GradeBadge(grade = 9.8, source = GradeSource.BLOCKED)
                }
            }
        }
        assertEquals(0, rule.onAllNodes(hasText("NM/M")).fetchSemanticsNodes().size)
        rule.onNodeWithText("RAW").assertIsDisplayed()
    }
}
