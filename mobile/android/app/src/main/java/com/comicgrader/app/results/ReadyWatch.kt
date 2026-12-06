package com.comicgrader.app.results

import com.comicgrader.app.network.comicGraderJson
import kotlinx.serialization.Serializable
import java.io.File

/** One thing to tell the owner: a comic is ready for its audit, or could not be assessed. */
data class ReadyNews(val submissionId: String, val title: String, val text: String)

/**
 * Notices when a comic the phone saw being assessed is ready for its audit, or could not be assessed
 * (alpha plan M4.4, gap G17). What it saw is kept in [file], so a check after the app was closed still
 * knows. Each change is told once; a comic first seen already finished is not told at all.
 */
class ReadyWatch(private val file: File) {
    @Serializable
    private data class Seen(val waiting: Set<String> = emptySet())

    private var seen: Seen = runCatching { comicGraderJson.decodeFromString(Seen.serializer(), file.readText()) }
        .getOrDefault(Seen())

    /** True while a comic is still being assessed or uploaded, so the check should keep running. */
    fun waiting(): Boolean = seen.waiting.isNotEmpty()

    /** Takes the newest History page and returns what changed since the last look. */
    @Synchronized
    fun update(page: HistoryPage): List<ReadyNews> {
        val now = page.items.associateBy { it.submissionId }
        val news = seen.waiting.mapNotNull { id ->
            val item = now[id] ?: return@mapNotNull null
            val name = item.title?.takeIf { it.isNotBlank() }
            when (item.stateCode) {
                in READY -> ReadyNews(id, "${name ?: "Your comic"} is ready for your audit", "Open it to continue on the web.")
                "needs_attention" -> ReadyNews(id, if (name != null) "$name could not be assessed" else "A comic could not be assessed",
                    item.failure?.message?.takeIf { it.isNotBlank() } ?: "Open it to see what to do.")
                else -> null
            }
        }
        // Still waiting: what was waiting and is still being assessed, plus anything newly being assessed.
        // A comic that dropped off the first page is let go rather than watched for ever.
        val stillWaiting = now.values.filter { it.stateCode in WAITING }.map { it.submissionId }.toSet()
        seen = Seen(stillWaiting)
        file.parentFile?.mkdirs()
        file.writeText(comicGraderJson.encodeToString(Seen.serializer(), seen))
        return news
    }

    companion object {
        /** History states that mean the comic is still on its way to its audit. */
        val WAITING = setOf("processing", "uploading")

        /** History states that mean the assessment is done and the audit can start (or has). */
        val READY = setOf("ready", "in_review", "completed")

        const val FILE_NAME = "ready_watch.json"
    }
}
