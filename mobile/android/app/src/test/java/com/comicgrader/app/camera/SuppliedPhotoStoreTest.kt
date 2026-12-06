package com.comicgrader.app.camera

import android.graphics.Bitmap
import androidx.test.ext.junit.runners.AndroidJUnit4
import java.io.ByteArrayOutputStream
import java.io.File
import kotlin.test.*
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SuppliedPhotoStoreTest {
    @Test fun batchRetainsExactBytesAcrossReopenAndAssignmentAndChecksScanOwnership() {
        val root = kotlin.io.path.createTempDirectory("supplied").toFile()
        try {
            val original = ByteArrayOutputStream().apply {
                Bitmap.createBitmap(120, 160, Bitmap.Config.ARGB_8888).compress(Bitmap.CompressFormat.JPEG, 95, this)
            }.toByteArray()
            val store = SuppliedPhotoStore(root, CaptureFileDurability {}, { 123L })
            val first = store.add("scan_one", original.inputStream())
            val second = store.add("scan_one", original.inputStream())
            val reopened = SuppliedPhotoStore(root, CaptureFileDurability {})
            assertEquals(listOf(first, second), reopened.forScan("scan_one"))
            assertTrue(reopened.forScan("scan_two").isEmpty())
            assertContentEquals(original, reopened.verifiedFile(first, "scan_one").readBytes())
            assertFailsWith<IllegalArgumentException> { reopened.verifiedFile(first, "scan_two") }
            reopened.assigned(first.id)
            reopened.assigned(first.id)
            assertEquals(listOf(second), reopened.forScan("scan_one"))
            assertContentEquals(original, File(first.path).readBytes())
            File(second.path).appendText("mutation")
            assertFailsWith<IllegalArgumentException> { reopened.verifiedFile(second, "scan_one") }
        } finally { root.deleteRecursively() }
    }
}
