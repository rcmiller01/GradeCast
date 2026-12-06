package com.comicgrader.app.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.ui.components.GradeBadge
import com.comicgrader.app.ui.components.GradeSource
import com.comicgrader.app.ui.settings.AppearanceSection
import java.io.File
import kotlin.math.roundToInt
import kotlin.test.assertEquals
import kotlin.test.assertNotEquals
import kotlin.test.assertTrue
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

/** Reads the colour tokens straight from the design files at the repo root. */
private fun designColors(fileName: String): Map<String, Color> {
    var dir: File? = File("").absoluteFile
    var file: File? = null
    while (dir != null && file == null) {
        File(dir, fileName).takeIf { it.isFile }?.let { file = it }
        dir = dir.parentFile
    }
    val text = requireNotNull(file) { "$fileName not found above ${File("").absolutePath}" }.readText()
    val front = text.split("---")[1]
    val block = front.substringAfter("colors:").substringBefore("typography:")
    val out = LinkedHashMap<String, Color>()
    Regex("""^\s{2}([a-z0-9-]+): "([^"]+)"""", RegexOption.MULTILINE).findAll(block).forEach { m ->
        val (name, raw) = m.destructured
        out[name] = parseColor(raw)
    }
    return out
}

private fun parseColor(raw: String): Color {
    if (raw.startsWith("#")) return Color(0xFF000000 or raw.substring(1).toLong(16))
    val m = Regex("""rgba\(([\d.]+),\s*([\d.]+),\s*([\d.]+),\s*([\d.]+)\)""").matchEntire(raw)
        ?: error("Unsupported colour $raw")
    val (r, g, b, a) = m.destructured
    return Color(r.toDouble().roundToInt(), g.toDouble().roundToInt(), b.toDouble().roundToInt(), (a.toDouble() * 255).roundToInt())
}

/** Audit R1: one token source. If anyone edits a design file or SlabColors.kt alone, this fails. */
class SlabNightParityTest {
    @Test
    fun darkTokensEqualDesignMd() = assertParity("DESIGN.md", SlabNightDark)

    @Test
    fun lightTokensEqualDesignLightMd() = assertParity("DESIGN.light.md", SlabNightLight)

    @Test
    fun bothThemesHaveTheSameTokenNames() {
        assertEquals(SlabNightDark.asMap().keys, SlabNightLight.asMap().keys)
        assertEquals(70, SlabNightDark.asMap().size)
    }

    private fun assertParity(fileName: String, tokens: SlabColors) {
        val expected = designColors(fileName)
        val actual = tokens.asMap()
        assertEquals(expected.keys, actual.keys, "token names differ from $fileName")
        expected.forEach { (name, color) -> assertEquals(color, actual.getValue(name), "$name differs from $fileName") }
    }
}

/** The Material 3 mapping table in DESIGN.md. */
class SlabNightMappingTest {
    @Test
    fun darkSchemeFollowsTheMappingTable() {
        val c = SlabNightDark
        val s = c.toColorScheme(dark = true)
        assertEquals(c.accent, s.primary)
        assertEquals(c.textOnAccent, s.onPrimary)
        assertEquals(c.surfacePage, s.background)
        assertEquals(c.surfacePage, s.surface, "M3 'surface' is the screen")
        assertEquals(c.surfacePage, s.surfaceTint, "tonal elevation must not add a teal cast")
        assertEquals(c.surface, s.surfaceContainer)
        assertEquals(c.surfaceSheet, s.surfaceContainerHigh)
        assertEquals(c.surfaceRaised, s.surfaceVariant)
        assertEquals(c.danger, s.error)
        assertEquals(c.onDanger, s.onError)
        assertEquals(c.borderStrong, s.outline)
        assertEquals(c.surfaceInverse, s.inverseSurface)
        assertEquals(c.accentInverse, s.inversePrimary)
        assertEquals(c.info, s.tertiary)
    }

    @Test
    fun lightSchemeUsesTheLightValuesUnderTheSameRoles() {
        val s = SlabNightLight.toColorScheme(dark = false)
        assertEquals(Color(0xFF006F66), s.primary)
        assertEquals(Color(0xFFF3F4F6), s.background)
        assertEquals(Color(0xFFFFFFFF), s.surfaceContainerLow)
        assertNotEquals(SlabNightDark.toColorScheme(true).primary, s.primary)
    }

    @Test
    fun systemFollowsTheDeviceAndAnOverrideWins() {
        assertTrue(resolveDark(ThemePreference.SYSTEM, systemDark = true))
        assertTrue(!resolveDark(ThemePreference.SYSTEM, systemDark = false))
        assertTrue(resolveDark(ThemePreference.DARK, systemDark = false))
        assertTrue(!resolveDark(ThemePreference.LIGHT, systemDark = true))
    }

    @Test
    fun gradeBandsMatchTheDesignThresholds() {
        listOf(10.0 to 1, 9.8 to 1, 9.6 to 2, 9.0 to 2, 8.5 to 3, 8.0 to 3, 7.5 to 4, 6.0 to 4, 5.5 to 5, 4.0 to 5, 3.5 to 6, 0.5 to 6)
            .forEach { (grade, band) -> assertEquals(band, gradeBand(grade), "grade $grade") }
    }

    @Test
    fun everyBandHasAFillAndItsOwnInkInBothThemes() {
        for (theme in listOf(SlabNightDark, SlabNightLight)) {
            val fills = (1..6).map { theme.bandFill(it) }
            assertEquals(6, fills.toSet().size, "six distinct band fills")
            (1..6).forEach { assertNotEquals(theme.bandFill(it), theme.bandInk(it)) }
        }
    }
}

class ThemePreferenceStoreTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private fun store() = ThemePreferenceStore.fromFile(tmp.root.resolve("theme.preferences_pb"))

    @Test
    fun defaultsToSystemAndSavesAnOverride() = runBlocking {
        val s = store()
        assertEquals(ThemePreference.SYSTEM, s.preference.first())
        s.set(ThemePreference.LIGHT)
        assertEquals(ThemePreference.LIGHT, s.preference.first())
        s.set(ThemePreference.DARK)
        assertEquals(ThemePreference.DARK, s.preference.first())
        s.set(ThemePreference.SYSTEM) // choosing System clears the override
        assertEquals(ThemePreference.SYSTEM, s.preference.first())
    }

    @Test
    fun unknownOrMissingValuesFallBackToSystem() {
        assertEquals(ThemePreference.SYSTEM, ThemePreferenceStore.parse(null))
        assertEquals(ThemePreference.SYSTEM, ThemePreferenceStore.parse("sepia"))
        assertEquals(ThemePreference.SYSTEM, ThemePreferenceStore.parse("SYSTEM"))
        assertEquals(ThemePreference.DARK, ThemePreferenceStore.parse("DARK"))
    }
}

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SlabNightComposeTest {
    @get:Rule
    val rule = createComposeRule()

    @Test
    fun explicitDarkAndLightProvideTheirOwnTokensAndMaterialRoles() {
        var darkAccent = Color.Unspecified
        var lightAccent = Color.Unspecified
        var darkPrimary = Color.Unspecified
        rule.setContent {
            ComicGraderTheme(themePreference = ThemePreference.DARK) {
                darkAccent = Slab.colors.accent; darkPrimary = MaterialTheme.colorScheme.primary
            }
            ComicGraderTheme(themePreference = ThemePreference.LIGHT) { lightAccent = Slab.colors.accent }
        }
        assertEquals(Color(0xFF3FC8B4), darkAccent)
        assertEquals(darkAccent, darkPrimary)
        assertEquals(Color(0xFF006F66), lightAccent)
    }

    @Test
    @Config(sdk = [34], qualifiers = "night")
    fun systemFollowsADarkDevice() {
        var accent = Color.Unspecified
        rule.setContent { ComicGraderTheme { accent = Slab.colors.accent } }
        assertEquals(SlabNightDark.accent, accent)
    }

    @Test
    @Config(sdk = [34], qualifiers = "notnight")
    fun systemFollowsALightDevice() {
        var accent = Color.Unspecified
        rule.setContent { ComicGraderTheme { accent = Slab.colors.accent } }
        assertEquals(SlabNightLight.accent, accent)
    }

    @Test
    fun appearanceShowsThreeChoicesMarksTheSavedOneAndReportsAChange() {
        val changes = mutableListOf<ThemePreference>()
        rule.setContent {
            ComicGraderTheme(themePreference = ThemePreference.DARK) {
                AppearanceSection(selected = ThemePreference.DARK, onChange = { changes += it })
            }
        }
        rule.onNodeWithText("Appearance").assertIsDisplayed()
        rule.onNodeWithText("System").assertIsDisplayed()
        rule.onNodeWithText("Dark").assertIsSelected()
        rule.onNodeWithText("Light").performClick()
        assertEquals(listOf(ThemePreference.LIGHT), changes)
    }

    @Test
    fun theGradePillPrintsTheNumberAndOnlyAiGradesGetATag() {
        rule.setContent {
            ComicGraderTheme(themePreference = ThemePreference.DARK) {
                androidx.compose.foundation.layout.Column {
                    GradeBadge(grade = 9.4, source = GradeSource.AI)
                    GradeBadge(grade = 6.5, source = GradeSource.HUMAN)
                    GradeBadge(grade = null, source = GradeSource.RAW)
                }
            }
        }
        rule.onNodeWithText("9.4").assertIsDisplayed()
        rule.onNodeWithText("AI").assertIsDisplayed()
        rule.onNodeWithText("6.5").assertIsDisplayed()
        rule.onNodeWithText("RAW").assertIsDisplayed()
        assertEquals(1, rule.onAllNodesWithTextCount("AI"))
    }
}

private fun androidx.compose.ui.test.junit4.ComposeContentTestRule.onAllNodesWithTextCount(text: String): Int =
    onAllNodes(androidx.compose.ui.test.hasText(text)).fetchSemanticsNodes().size
