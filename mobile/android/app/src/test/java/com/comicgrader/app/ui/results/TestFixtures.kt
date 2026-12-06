package com.comicgrader.app.ui.results

import kotlinx.serialization.json.Json

/** Loads checked-in backend-projected fixtures from test resources. */
internal object TestFixtures {
    fun parse(text: String): kotlinx.serialization.json.JsonObject =
        Json.parseToJsonElement(text).let { it as kotlinx.serialization.json.JsonObject }

    fun load(name: String): kotlinx.serialization.json.JsonObject =
        parse(
            TestFixtures::class.java.getResourceAsStream("/fixtures/$name")
                ?.bufferedReader()?.use { it.readText() }
                ?: error("fixture not found: $name"),
        )
}
