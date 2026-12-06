package com.comicgrader.app.telemetry

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class TelemetryEventStoreTest {
    @get:Rule
    val tmp = TemporaryFolder()

    @Test
    fun `events survive reopen and acknowledge by id`() {
        val file = tmp.newFile("events.jsonl")
        val first = DurableTelemetryEvent(
            eventId = "event-1",
            eventType = "upload_started",
            recordName = "scan-1",
            network = NetworkSnapshot(transport = "wifi", validated = true),
        )
        val second = DurableTelemetryEvent(
            eventId = "event-2",
            eventType = "upload_finished",
            recordName = "scan-1",
            network = NetworkSnapshot(transport = "cellular", metered = true),
        )

        TelemetryEventStore.fromFile(file).apply {
            append(first)
            append(second)
        }
        val reopened = TelemetryEventStore.fromFile(file)
        assertEquals(listOf("event-1", "event-2"), reopened.pending().map { it.eventId })

        reopened.acknowledge(setOf("event-1"))
        assertEquals(listOf("event-2"), reopened.pending().map { it.eventId })
        assertFalse(file.readText().contains("Authorization"))
    }
}
