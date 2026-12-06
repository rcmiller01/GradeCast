package com.comicgrader.app.results

import com.comicgrader.app.network.comicGraderJson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * "Grade ready" on Android (alpha plan M4.4, gap G17). The email comes from the server (M2.3); the phone
 * also tells its owner, whether the app is open, in the background or closed: a check every so often while
 * a comic is being assessed, which notices when it is ready for its audit or could not be assessed. Only a
 * change the phone saw happen is told, so opening the app on an old account says nothing about old comics.
 */
class ReadyWatchTest {
    @get:Rule
    val folder = TemporaryFolder()

    private fun page(vararg rows: Pair<String, String>) = comicGraderJson.decodeFromString(HistoryPage.serializer(),
        """{"items":[${rows.joinToString(",") { (id, state) ->
            """{"submission_id":"$id","state":"$state","title":${if (id == "s1") "\"X-Men #241\"" else "null"},
            "failure":${if (state == "needs_attention") """{"message":"The back cover photo is too blurry."}""" else "null"}}"""
        }}],"next_cursor":null}""")

    @Test
    fun `a comic seen being assessed is told once when it is ready or could not be assessed`() {
        val watch = ReadyWatch(folder.newFile("watch.json").apply { delete() })
        assertEquals(emptyList<ReadyNews>(), watch.update(page("s1" to "processing", "s2" to "processing", "s3" to "completed")))
        assertTrue(watch.waiting())
        val news = watch.update(page("s1" to "ready", "s2" to "needs_attention", "s3" to "completed"))
        assertEquals(listOf(
            ReadyNews("s1", "X-Men #241 is ready for your audit", "Open it to continue on the web."),
            ReadyNews("s2", "A comic could not be assessed", "The back cover photo is too blurry."),
        ), news)
        assertEquals(emptyList<ReadyNews>(), watch.update(page("s1" to "ready", "s2" to "needs_attention")))   // told once
        assertFalse(watch.waiting())                                           // nothing left to check for
    }

    @Test
    fun `what was seen survives the app being closed`() {
        val file = folder.newFile("watch.json").apply { delete() }
        ReadyWatch(file).update(page("s1" to "processing"))
        val news = ReadyWatch(file).update(page("s1" to "in_review"))
        assertEquals(listOf("s1"), news.map { it.submissionId })
    }

    @Test
    fun `a comic first seen already finished says nothing`() {
        val watch = ReadyWatch(folder.newFile("watch.json").apply { delete() })
        assertEquals(emptyList<ReadyNews>(), watch.update(page("s1" to "ready", "s2" to "completed")))
        assertFalse(watch.waiting())
    }

    @Test
    fun `a comic still uploading is waited for too`() {
        val watch = ReadyWatch(folder.newFile("watch.json").apply { delete() })
        watch.update(page("s1" to "uploading"))
        assertTrue(watch.waiting())
        assertEquals(listOf("s1"), watch.update(page("s1" to "ready")).map { it.submissionId })
    }
}
