package com.comicgrader.app.config

import android.Manifest
import android.os.SystemClock
import android.view.View
import android.view.ViewGroup
import android.view.accessibility.AccessibilityNodeInfo
import androidx.camera.view.PreviewView
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.rule.GrantPermissionRule
import com.comicgrader.app.BuildConfig
import com.comicgrader.app.MainActivity
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.BindException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** Installed production Activity/config/Retry wiring; no grade or photo requests. */
@RunWith(AndroidJUnit4::class)
class CaptureConfigInstrumentedTest {
    @get:Rule val cameraPermission = GrantPermissionRule.grant(Manifest.permission.CAMERA)
    private val automation get() = InstrumentationRegistry.getInstrumentation().uiAutomation

    private fun nodes(): List<AccessibilityNodeInfo> {
        val found = mutableListOf<AccessibilityNodeInfo>()
        fun visit(node: AccessibilityNodeInfo?) {
            if (node == null) return
            found.add(node)
            repeat(node.childCount) { visit(node.getChild(it)) }
        }
        visit(automation.rootInActiveWindow)
        return found
    }

    private fun node(text: String): AccessibilityNodeInfo? = nodes()
        .firstOrNull { it.text?.toString() == text }

    private fun awaitText(text: String) {
        val end = SystemClock.elapsedRealtime() + 15_000
        while (node(text) == null && SystemClock.elapsedRealtime() < end) SystemClock.sleep(100)
        assertNotNull("Missing screen text: $text; app labels=" + nodes()
            .filter { it.packageName?.toString() == "com.comicgrader.app" }
            .mapNotNull { it.text?.toString() }, node(text))
    }

    private fun awaitMissingText(text: String) {
        val end = SystemClock.elapsedRealtime() + 15_000
        while (node(text) != null && SystemClock.elapsedRealtime() < end) SystemClock.sleep(100)
        assertNull("Stale screen text remained visible: $text", node(text))
    }

    private fun click(text: String) {
        val candidates = nodes()
        for (candidate in candidates.filter { it.text?.toString() == text }) {
            var target: AccessibilityNodeInfo? = candidate
            while (target != null) {
                if (target.isClickable && target.isEnabled) {
                    assertTrue(target.performAction(AccessibilityNodeInfo.ACTION_CLICK))
                    return
                }
                target = target.parent
            }
        }
        fail("No enabled action: $text")
    }

    private fun awaitStreamingPreview(scenario: ActivityScenario<MainActivity>): PreviewView {
        var streaming: PreviewView? = null
        val end = SystemClock.elapsedRealtime() + 15_000
        fun find(view: View): PreviewView? {
            if (view is PreviewView) return view
            if (view is ViewGroup) repeat(view.childCount) { index ->
                find(view.getChildAt(index))?.let { return it }
            }
            return null
        }
        while (streaming == null && SystemClock.elapsedRealtime() < end) {
            scenario.onActivity { activity ->
                val preview = find(activity.window.decorView)
                if (preview?.previewStreamState?.value == PreviewView.StreamState.STREAMING) {
                    assertEquals(PreviewView.ImplementationMode.COMPATIBLE, preview.implementationMode)
                    streaming = preview
                }
            }
            if (streaming == null) SystemClock.sleep(100)
        }
        assertNotNull("Preview did not resume streaming", streaming)
        return streaming!!
    }

    @Test
    fun failedBootstrapAfterRecreationCanRetryIntoPlanSelection() {
        // Never run this fixture against beta/production or use the user's tokens.
        assumeTrue(BuildConfig.ALLOW_DEV_AUTH)
        assumeTrue(BuildConfig.SERVER_BASE_URL == "http://127.0.0.1:5030/")
        val healthy = AtomicBoolean(false)
        val releasePlans = CountDownLatch(1)
        val paths = java.util.Collections.synchronizedList(mutableListOf<String>())
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path.orEmpty()
                paths.add(path)
                if (!healthy.get()) return MockResponse().setResponseCode(503)
                return when (path) {
                    "/grading-pipeline/slot-plans" -> {
                        check(releasePlans.await(15, TimeUnit.SECONDS))
                        MockResponse().setBody("""{"plans":[{"name":"config_retry_fixture","version":1,"deprecated":false,"capture_api_enabled":true,"slots":[{"id":"front_flat","archetype":"flat","order":1,"required_for_capture":true,"required_for_finalization":true,"guide":{"title":"Fixture","body":"Test only"}}]}]}""")
                    }
                    "/quality/thresholds" -> MockResponse().setBody("""{"policy_version":"fixture","enabled":true,"dry_run":false,"severity_verdicts":{},"analysis_failure_verdict":"block","thresholds":{},"view_archetypes":{},"archetype_overrides":{}}""")
                    "/grading-pipeline/guide-strings" -> MockResponse().setBody("""{"catalog_version":"fixture","strings":{}}""")
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }
        try {
            server.start(5030)
        } catch (_: BindException) {
            // The live-backend connected gate owns this device port through
            // adb reverse. This fixture is proven separately without that
            // tunnel; skip it when both gates share one connected invocation.
            assumeTrue("device port 5030 is reserved by the backend tunnel", false)
            return
        }
        try {
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                awaitText("Scan")
                // A fresh CaptureViewModel must use the retained bootstrap's
                // repository, not a new never-refreshed copy after rotation.
                scenario.recreate()
                awaitText("Scan")
                click("Scan")
                awaitText("Couldn’t load capture settings")
                assertNotNull(node("Retry"))
                assertNull(node("Not ready"))
                healthy.set(true)
                click("Retry")
                awaitText("Loading capture settings…")
                awaitMissingText("Retry")
                releasePlans.countDown()
                awaitText("Choose a scan plan to start capturing.")
                awaitText("config_retry_fixture")
                awaitMissingText("Couldn’t load capture settings")
                val firstPreview = awaitStreamingPreview(scenario)
                scenario.recreate()
                awaitText("Choose a scan plan to start capturing.")
                val recreatedPreview = awaitStreamingPreview(scenario)
                assertNotSame(firstPreview, recreatedPreview)
                assertTrue(paths.containsAll(listOf("/grading-pipeline/slot-plans", "/quality/thresholds", "/grading-pipeline/guide-strings")))
                assertTrue(paths.all { it in setOf("/grading-pipeline/slot-plans", "/quality/thresholds", "/grading-pipeline/guide-strings") })
                // Stop at the chooser: never select a plan or trigger capture.
            }
        } finally {
            releasePlans.countDown()
            server.shutdown()
        }
    }
}
