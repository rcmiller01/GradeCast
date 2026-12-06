package com.comicgrader.app.telemetry

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.SystemClock
import com.comicgrader.app.network.comicGraderJson
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import okhttp3.Call
import okhttp3.EventListener
import okhttp3.Handshake
import okhttp3.Protocol
import java.io.File
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Proxy
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

@Serializable
data class NetworkSnapshot(
    val transport: String,
    val underlyingTransport: String? = null,
    val validated: Boolean = false,
    val metered: Boolean = false,
    val roaming: Boolean = false,
    val vpnActive: Boolean = false,
)

@Serializable
data class DurableTelemetryEvent(
    val schemaVersion: Int = 1,
    val eventId: String = UUID.randomUUID().toString(),
    val eventType: String,
    val utcEpochMillis: Long = System.currentTimeMillis(),
    val elapsedRealtimeMillis: Long = monotonicMillis(),
    val recordName: String? = null,
    val attempt: Int? = null,
    val requestPath: String? = null,
    val network: NetworkSnapshot? = null,
    val durationMillis: Long? = null,
    val attributes: Map<String, String> = emptyMap(),
)

private fun monotonicMillis(): Long = try {
    SystemClock.elapsedRealtime()
} catch (_: RuntimeException) {
    System.nanoTime() / 1_000_000L
}

class NetworkClassifier(private val connectivityManager: ConnectivityManager) {
    fun snapshot(): NetworkSnapshot {
        val active = connectivityManager.activeNetwork
        val capabilities = active?.let(connectivityManager::getNetworkCapabilities)
        if (capabilities == null) return NetworkSnapshot(
            transport = "unknown",
            metered = connectivityManager.isActiveNetworkMetered,
        )

        val physical = physicalTransport(capabilities)
        val vpn = capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
        val underlying = if (vpn) {
            physical ?: connectivityManager.allNetworks.asSequence()
                .filter { it != active }
                .mapNotNull(connectivityManager::getNetworkCapabilities)
                .firstNotNullOfOrNull(::physicalTransport)
        } else {
            null
        }
        return NetworkSnapshot(
            transport = if (vpn) "vpn" else physical ?: "unknown",
            underlyingTransport = underlying,
            validated = capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED),
            metered = connectivityManager.isActiveNetworkMetered,
            roaming = !capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_ROAMING),
            vpnActive = vpn,
        )
    }

    companion object {
        fun physicalTransport(capabilities: NetworkCapabilities): String? = when {
            capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
            capabilities.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cellular"
            capabilities.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
            else -> null
        }
    }
}

/** Bounded append-only JSONL ledger. Partial final lines are ignored on read. */
class TelemetryEventStore private constructor(private val file: File) {
    @Synchronized
    fun append(event: DurableTelemetryEvent) {
        file.parentFile?.mkdirs()
        file.appendText(comicGraderJson.encodeToString(event) + "\n")
        compactIfNeeded()
    }

    @Synchronized
    fun pending(limit: Int = 250): List<DurableTelemetryEvent> {
        if (!file.exists()) return emptyList()
        return file.useLines { lines ->
            lines.mapNotNull { line ->
                runCatching { comicGraderJson.decodeFromString<DurableTelemetryEvent>(line) }
                    .getOrNull()
            }.take(limit).toList()
        }
    }

    @Synchronized
    fun acknowledge(eventIds: Set<String>) {
        if (!file.exists() || eventIds.isEmpty()) return
        rewrite(pending(MAX_EVENTS).filterNot { it.eventId in eventIds })
    }

    private fun compactIfNeeded() {
        if (file.length() <= MAX_BYTES) return
        val retained = pending(MAX_EVENTS).takeLast(RETAINED_EVENTS)
        rewrite(retained)
    }

    private fun rewrite(events: List<DurableTelemetryEvent>) {
        val tmp = File(file.parentFile, file.name + ".tmp")
        tmp.writeText(events.joinToString(separator = "\n", postfix = if (events.isEmpty()) "" else "\n") {
            comicGraderJson.encodeToString(it)
        })
        if (!tmp.renameTo(file)) {
            file.writeBytes(tmp.readBytes())
            tmp.delete()
        }
    }

    companion object {
        private const val MAX_BYTES = 2L * 1024L * 1024L
        private const val MAX_EVENTS = 2_000
        private const val RETAINED_EVENTS = 1_000

        fun fromContext(context: Context): TelemetryEventStore = TelemetryEventStore(
            File(context.applicationContext.filesDir, "telemetry/pending.jsonl"),
        )

        fun fromFile(file: File): TelemetryEventStore = TelemetryEventStore(file)
    }
}

/**
 * Creates one timing listener per call. Only the path and phase durations are
 * retained. Headers, query strings, bodies, OCR, and image content are never
 * recorded.
 */
class NetworkTelemetry private constructor(
    private val store: TelemetryEventStore,
    private val classifier: NetworkClassifier,
) : EventListener.Factory {
    override fun create(call: Call): EventListener = TimingListener(store, classifier, call)

    fun recordWorker(eventType: String, recordName: String, attempt: Int) {
        store.append(
            DurableTelemetryEvent(
                eventType = eventType,
                recordName = recordName,
                attempt = attempt,
                network = classifier.snapshot(),
            ),
        )
    }

    private class TimingListener(
        private val store: TelemetryEventStore,
        private val classifier: NetworkClassifier,
        call: Call,
    ) : EventListener() {
        private val startedAt = SystemClock.elapsedRealtime()
        private val path = call.request().url.encodedPath
        private val recordName = call.request().url.pathSegments
            .let { segments ->
                val marker = segments.indexOf("capture-submissions")
                segments.getOrNull(marker + 1)?.takeIf { marker >= 0 && it.isNotBlank() }
            }
        private val starts = ConcurrentHashMap<String, Long>()
        private val durations = ConcurrentHashMap<String, String>()
        private val startNetwork = classifier.snapshot()

        override fun dnsStart(call: Call, domainName: String) = start("dns")
        override fun dnsEnd(call: Call, domainName: String, inetAddressList: List<java.net.InetAddress>) = end("dns")
        override fun connectStart(call: Call, inetSocketAddress: InetSocketAddress, proxy: Proxy) = start("connect")
        override fun connectEnd(call: Call, inetSocketAddress: InetSocketAddress, proxy: Proxy, protocol: Protocol?) = end("connect")
        override fun secureConnectStart(call: Call) = start("tls")
        override fun secureConnectEnd(call: Call, handshake: Handshake?) = end("tls")
        override fun requestBodyStart(call: Call) = start("request_body")
        override fun requestBodyEnd(call: Call, byteCount: Long) {
            end("request_body")
            durations["request_bytes"] = byteCount.toString()
        }
        override fun responseHeadersStart(call: Call) {
            durations["time_to_first_byte_ms"] =
                (SystemClock.elapsedRealtime() - startedAt).toString()
        }
        override fun callEnd(call: Call) = finish("network_call_completed", null)
        override fun callFailed(call: Call, ioe: IOException) = finish(
            "network_call_failed",
            ioe.javaClass.simpleName,
        )

        private fun start(name: String) {
            starts[name] = SystemClock.elapsedRealtime()
        }

        private fun end(name: String) {
            starts.remove(name)?.let { durations["${name}_ms"] =
                (SystemClock.elapsedRealtime() - it).toString()
            }
        }

        private fun finish(type: String, failureClass: String?) {
            if (recordName == null) return
            val endNetwork = classifier.snapshot()
            val attributes = durations.toMutableMap().apply {
                put("transport_end", endNetwork.transport)
                put("network_changed", (endNetwork != startNetwork).toString())
                failureClass?.let { put("failure_class", it) }
            }
            store.append(
                DurableTelemetryEvent(
                    eventType = type,
                    recordName = recordName,
                    requestPath = path,
                    network = startNetwork,
                    durationMillis = SystemClock.elapsedRealtime() - startedAt,
                    attributes = attributes,
                ),
            )
        }
    }

    companion object {
        fun fromContext(context: Context): NetworkTelemetry {
            val app = context.applicationContext
            return NetworkTelemetry(
                TelemetryEventStore.fromContext(app),
                NetworkClassifier(app.getSystemService(ConnectivityManager::class.java)),
            )
        }
    }
}
