package com.comicgrader.app.retake

import android.net.Uri
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.File
import kotlin.io.path.createTempFile
import com.comicgrader.app.jobs.CaptureFileEvidence
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class RetakeLinkTest {
    @Test fun `strict deep link carries identifiers only`() {
        val link = RetakeActivity.parseRetakeLink(Uri.parse("comicgrader://retake?submission_id=sub-1&job_id=job-1&plan_id=plan-1"))
        assertEquals(RetakeLink("sub-1", "job-1", "plan-1"), link)
    }
    @Test fun `malformed link is rejected`() {
        assertThrows(IllegalArgumentException::class.java) {
            RetakeActivity.parseRetakeLink(Uri.parse("https://retake?submission_id=../../x&job_id=j"))
        }
    }
    @Test fun `quality result cannot accept a changed or reselected photo`() {
        val file = createTempFile("checked-retake", ".jpg").toFile().apply { writeBytes(byteArrayOf(1, 2, 3)) }
        val checked = CheckedRetakeCapture("front_flat", file.path, requireNotNull(CaptureFileEvidence.forPath(file.path).sha256))
        assertTrue(checked.matches("front_flat", mapOf("front_flat" to file.path)))
        assertFalse(checked.matches("back_flat", mapOf("front_flat" to file.path)))
        file.writeBytes(byteArrayOf(9))
        assertFalse(checked.matches("front_flat", mapOf("front_flat" to file.path)))
    }
}
