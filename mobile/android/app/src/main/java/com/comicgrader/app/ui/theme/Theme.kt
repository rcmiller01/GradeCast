package com.comicgrader.app.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.ReadOnlyComposable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/**
 * Slab Night (DESIGN.md / DESIGN.light.md, approved 2026-10-08): covers first, one teal accent,
 * six colour-blind-safe grade bands, dark and light as equal themes with the same token names.
 *
 * Colour values live in [SlabColors] (generated from the two design files and checked against
 * them by SlabNightParityTest). This file maps them onto Material 3 roles exactly as the design's
 * "Compose ColorScheme mapping" table says, and exposes the roles Material does not have
 * (success, warning, info, offline, the six grade bands, ...) through [Slab].
 *
 * Rules that still apply (mobile/CLAUDE.md): teal is the only action colour; grade colours encode
 * a grade and are never decoration; the grade is always printed beside its colour.
 */

/** The theme tokens for the active theme. Read them through [Slab.colors]. */
val LocalSlabColors = staticCompositionLocalOf { SlabNightDark }

object Slab {
    val colors: SlabColors
        @Composable @ReadOnlyComposable get() = LocalSlabColors.current
}

/** System follows the OS (the default); Dark and Light are a per-device override saved in Settings. */
enum class ThemePreference { SYSTEM, DARK, LIGHT }

/** Whether the app should draw dark, given the saved preference and the OS setting. */
fun resolveDark(preference: ThemePreference, systemDark: Boolean): Boolean = when (preference) {
    ThemePreference.DARK -> true
    ThemePreference.LIGHT -> false
    ThemePreference.SYSTEM -> systemDark
}

/** Material 3 roles from Slab Night tokens (DESIGN.md "Compose ColorScheme mapping (Material 3)"). */
fun SlabColors.toColorScheme(dark: Boolean): ColorScheme {
    val scrimOpaque = if (dark) Color(0xFF050709) else Color(0xFF0F1215)
    return if (dark) {
        darkColorScheme(
            primary = primary, onPrimary = textOnAccent, primaryContainer = accentSubtle, onPrimaryContainer = textPrimary,
            inversePrimary = accentInverse,
            secondary = textSecondary, onSecondary = surface, secondaryContainer = accentSubtle, onSecondaryContainer = textPrimary,
            tertiary = info, onTertiary = surface, tertiaryContainer = infoSubtle, onTertiaryContainer = info,
            background = surfacePage, onBackground = textPrimary,
            surface = surfacePage, onSurface = textPrimary, surfaceVariant = surfaceRaised, onSurfaceVariant = textSecondary,
            surfaceTint = surfacePage, inverseSurface = surfaceInverse, inverseOnSurface = textInverse,
            error = danger, onError = onDanger, errorContainer = dangerSubtle, onErrorContainer = danger,
            outline = borderStrong, outlineVariant = borderSubtle, scrim = scrimOpaque,
            surfaceBright = surfaceHover, surfaceDim = surfacePage,
            surfaceContainerLowest = surfacePage, surfaceContainerLow = surface, surfaceContainer = surface,
            surfaceContainerHigh = surfaceSheet, surfaceContainerHighest = surfaceRaised,
        )
    } else {
        lightColorScheme(
            primary = primary, onPrimary = textOnAccent, primaryContainer = accentSubtle, onPrimaryContainer = textPrimary,
            inversePrimary = accentInverse,
            secondary = textSecondary, onSecondary = surface, secondaryContainer = accentSubtle, onSecondaryContainer = textPrimary,
            tertiary = info, onTertiary = surface, tertiaryContainer = infoSubtle, onTertiaryContainer = info,
            background = surfacePage, onBackground = textPrimary,
            surface = surfacePage, onSurface = textPrimary, surfaceVariant = surfaceRaised, onSurfaceVariant = textSecondary,
            surfaceTint = surfacePage, inverseSurface = surfaceInverse, inverseOnSurface = textInverse,
            error = danger, onError = onDanger, errorContainer = dangerSubtle, onErrorContainer = danger,
            outline = borderStrong, outlineVariant = borderSubtle, scrim = scrimOpaque,
            surfaceBright = surfaceHover, surfaceDim = surfacePage,
            surfaceContainerLowest = surfacePage, surfaceContainerLow = surface, surfaceContainer = surface,
            surfaceContainerHigh = surfaceSheet, surfaceContainerHighest = surfaceRaised,
        )
    }
}

// ---------- Grade bands ----------
// The six display bands from DESIGN.md. The grade number is always printed beside the colour.
// This is display banding for colour only (the same job the old eight-hue lookup did); grades,
// deductions and caps are still computed on the server and never here.

/** 1 Top (9.8-10), 2 Near Mint (9.0-9.6), 3 Very Fine (8.0-8.5), 4 Fine (6.0-7.5), 5 Very Good (4.0-5.5), 6 Low. */
fun gradeBand(grade: Double): Int = when {
    grade >= 9.8 -> 1
    grade >= 9.0 -> 2
    grade >= 8.0 -> 3
    grade >= 6.0 -> 4
    grade >= 4.0 -> 5
    else -> 6
}

fun SlabColors.bandFill(band: Int): Color = when (band) {
    1 -> band1; 2 -> band2; 3 -> band3; 4 -> band4; 5 -> band5; else -> band6
}

fun SlabColors.bandInk(band: Int): Color = when (band) {
    1 -> onBand1; 2 -> onBand2; 3 -> onBand3; 4 -> onBand4; 5 -> onBand5; else -> onBand6
}

// ---------- Typography ----------
// PWA fonts: Space Grotesk (display), Instrument Sans (body), IBM Plex Mono
// (mono). Android does not ship these; we map to the closest system families
// so the visual rhythm matches without bundling font assets in this port.
// A later ticket can add downloadable fonts via Compose FontFamily files.
private val DisplayFamily = FontFamily.SansSerif
private val BodyFamily = FontFamily.SansSerif
private val MonoFamily = FontFamily.Monospace

private val AppTypography = Typography(
    displayLarge = TextStyle(
        fontFamily = MonoFamily,
        fontWeight = FontWeight.W500,
        fontSize = 48.sp,
        lineHeight = 52.sp,
    ),
    displayMedium = TextStyle(
        fontFamily = MonoFamily,
        fontWeight = FontWeight.W500,
        fontSize = 36.sp,
        lineHeight = 40.sp,
    ),
    displaySmall = TextStyle(
        fontFamily = MonoFamily,
        fontWeight = FontWeight.W500,
        fontSize = 28.sp,
        lineHeight = 32.sp,
    ),
    headlineLarge = TextStyle(
        fontFamily = DisplayFamily,
        fontWeight = FontWeight.W600,
        fontSize = 26.sp,
        lineHeight = 32.sp,
    ),
    headlineMedium = TextStyle(
        fontFamily = DisplayFamily,
        fontWeight = FontWeight.W600,
        fontSize = 22.sp,
        lineHeight = 28.sp,
    ),
    headlineSmall = TextStyle(
        fontFamily = DisplayFamily,
        fontWeight = FontWeight.W600,
        fontSize = 20.sp,
        lineHeight = 26.sp,
    ),
    titleLarge = TextStyle(
        fontFamily = DisplayFamily,
        fontWeight = FontWeight.W600,
        fontSize = 18.sp,
        lineHeight = 24.sp,
    ),
    titleMedium = TextStyle(
        fontFamily = BodyFamily,
        fontWeight = FontWeight.W500,
        fontSize = 16.sp,
        lineHeight = 22.sp,
    ),
    titleSmall = TextStyle(
        fontFamily = BodyFamily,
        fontWeight = FontWeight.W500,
        fontSize = 14.sp,
        lineHeight = 20.sp,
    ),
    bodyLarge = TextStyle(
        fontFamily = BodyFamily,
        fontWeight = FontWeight.W400,
        fontSize = 16.sp,
        lineHeight = 24.sp,
    ),
    bodyMedium = TextStyle(
        fontFamily = BodyFamily,
        fontWeight = FontWeight.W400,
        fontSize = 14.sp,
        lineHeight = 20.sp,
    ),
    bodySmall = TextStyle(
        fontFamily = BodyFamily,
        fontWeight = FontWeight.W400,
        fontSize = 12.sp,
        lineHeight = 16.sp,
    ),
    labelLarge = TextStyle(
        fontFamily = BodyFamily,
        fontWeight = FontWeight.W500,
        fontSize = 14.sp,
        lineHeight = 18.sp,
    ),
    labelMedium = TextStyle(
        fontFamily = MonoFamily,
        fontWeight = FontWeight.W500,
        fontSize = 12.sp,
        lineHeight = 16.sp,
    ),
    labelSmall = TextStyle(
        fontFamily = MonoFamily,
        fontWeight = FontWeight.W500,
        fontSize = 10.sp,
        lineHeight = 14.sp,
    ),
)

/**
 * Dark is the default and only fully-realised scheme. The noir palette is the
 * product; light is provided so isSystemInDarkTheme() = false does not crash,
 * but the design system is dark-first.
 */

/**
 * The app theme. [themePreference] is the saved Dark / Light / System choice; [darkTheme] overrides
 * it outright (the camera screen forces dark, because the viewfinder stays dark in light mode).
 */
@Composable
fun ComicGraderTheme(
    themePreference: ThemePreference = ThemePreference.SYSTEM,
    darkTheme: Boolean? = null,
    gradeScale: com.comicgrader.app.grade.GradeScale? = null,
    content: @Composable () -> Unit,
) {
    val dark = darkTheme ?: resolveDark(themePreference, isSystemInDarkTheme())
    val tokens = if (dark) SlabNightDark else SlabNightLight
    CompositionLocalProvider(
        LocalSlabColors provides tokens,
        com.comicgrader.app.grade.LocalGradeScale provides gradeScale,
    ) {
        MaterialTheme(
            colorScheme = tokens.toColorScheme(dark),
            typography = AppTypography,
        ) {
            // Text outside a Surface otherwise defaults to black, which vanished on the dark page.
            CompositionLocalProvider(LocalContentColor provides tokens.textPrimary, content = content)
        }
    }
}
