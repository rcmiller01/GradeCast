package com.comicgrader.app.ui.theme

import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.ui.graphics.toArgb

/**
 * Edge to edge: the status bar and gesture area take their colour from the screen underneath
 * (DESIGN.md, Theme switching - Android), and their icons flip with the theme: light icons on dark,
 * dark icons on light. Called again whenever the resolved theme changes.
 */
@Composable
fun ApplySystemBars(activity: ComponentActivity, dark: Boolean) {
    DisposableEffect(activity, dark) {
        val transparent = android.graphics.Color.TRANSPARENT
        val style = SystemBarStyle.auto(transparent, transparent) { dark }
        activity.enableEdgeToEdge(statusBarStyle = style, navigationBarStyle = style)
        onDispose { }
    }
}
