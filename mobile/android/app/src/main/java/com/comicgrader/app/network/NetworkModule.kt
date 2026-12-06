package com.comicgrader.app.network

import com.comicgrader.app.auth.AuthHeaderInterceptor
import com.comicgrader.app.auth.IdentityProvider
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Authenticator
import okhttp3.EventListener
import okhttp3.OkHttpClient
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import java.util.concurrent.TimeUnit

// Wire format. ignoreUnknownKeys keeps the client forward-compatible with
// additive server fields; a removed or renamed pinned field still fails hard.
val comicGraderJson: Json = Json {
    ignoreUnknownKeys = true
    encodeDefaults = true
}

// Pretty-printing variant for the hidden debug screen dump.
val comicGraderJsonPretty: Json = Json {
    ignoreUnknownKeys = true
    encodeDefaults = true
    prettyPrint = true
}

object NetworkModule {

    /**
     * The shared OkHttp client. [identityProvider] is REQUIRED: there is no
     * null default, so every client carries either the debug identity or the
     * release bearer token and can never silently become anonymous.
     */
    private fun authenticatedBuilder(
        identityProvider: IdentityProvider,
        authenticator: Authenticator = Authenticator.NONE,
        eventListenerFactory: EventListener.Factory? = null,
    ): OkHttpClient.Builder = OkHttpClient.Builder()
        .addInterceptor(AuthHeaderInterceptor(identityProvider))
        .authenticator(authenticator)
        .apply {
            eventListenerFactory?.let(::eventListenerFactory)
        }

    fun okHttp(
        identityProvider: IdentityProvider,
        authenticator: Authenticator = Authenticator.NONE,
        eventListenerFactory: EventListener.Factory? = null,
    ): OkHttpClient = authenticatedBuilder(
        identityProvider,
        authenticator,
        eventListenerFactory,
    ).build()

    /**
     * Authenticated client for multipart uploads. Cold intake classification
     * can legitimately exceed OkHttp's 10-second read default, so the upload
     * leg gets bounded 60-second I/O and 90-second whole-call limits while
     * config and polling calls retain the shorter defaults above.
     */
    fun uploadHttp(
        identityProvider: IdentityProvider,
        authenticator: Authenticator = Authenticator.NONE,
        eventListenerFactory: EventListener.Factory? = null,
    ): OkHttpClient =
        authenticatedBuilder(identityProvider, authenticator, eventListenerFactory)
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(60, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .callTimeout(90, TimeUnit.SECONDS)
            .build()

    /**
     * [client] is REQUIRED (no default): callers must pass the interceptor-
     * carrying client from [okHttp]. A bare OkHttpClient still compiles at the
     * call site, which keeps tests honest about what they are building, but
     * this module itself never manufactures a header-less default.
     */
    fun retrofit(baseUrl: String, client: OkHttpClient): Retrofit =
        Retrofit.Builder()
            .baseUrl(baseUrl)
            .client(client)
            .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType()))
            .build()

    fun api(baseUrl: String, client: OkHttpClient): ComicGraderApi =
        retrofit(baseUrl, client).create(ComicGraderApi::class.java)

    /**
     * Client for the presigned PUT leg (ticket 11, adversarial gate 1). The
     * signed URL is issued for an anonymous bearer: stamping it with X-User-Id
     * both leaks identity to object storage and can break some signature
     * schemes that sign exact header sets. Built from the shared client via
     * newBuilder() with ONLY the auth interceptor removed; connection pool,
     * timeouts, and any future shared configuration carry over.
     */
    fun presignPutClient(identityProvider: IdentityProvider): OkHttpClient =
        okHttp(identityProvider).newBuilder().apply {
            // Drop only the auth interceptor; connection pool, timeouts, and
            // all other shared configuration carry over via newBuilder().
            // NOTE(ticket 10): fixed compile error here to unblock the build;
            // original call passed a list to the interceptors() getter.
            interceptors().removeAll { it is AuthHeaderInterceptor }
        }.build()
}
