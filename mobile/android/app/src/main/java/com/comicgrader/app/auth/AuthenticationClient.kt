package com.comicgrader.app.auth

import com.comicgrader.app.network.comicGraderJson
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.decodeFromString
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import retrofit2.Call
import retrofit2.Response
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import retrofit2.http.Body
import retrofit2.http.POST
import retrofit2.http.Path
import java.io.IOException
import java.time.Instant

interface AuthenticationApi {
    @POST("api/auth/login")
    fun login(@Body request: LoginRequest): Call<AuthResponse>

    @POST("api/auth/refresh")
    fun refresh(@Body request: RefreshRequest): Call<RefreshResponse>

    @POST("api/auth/logout")
    fun logout(@Body request: LogoutRequest): Call<Unit>

    // M5b: sign in with Google's identity token (Credential Manager).
    @POST("api/auth/provider/{provider}")
    fun providerSignIn(@Path("provider") provider: String, @Body request: ProviderTokenRequest): Call<AuthResponse>

    // M5b: the browser hand-off's one-time code (Sign in with Apple).
    @POST("api/auth/provider/redeem")
    fun redeemHandoff(@Body request: ProviderRedeemRequest): Call<AuthResponse>
}

class AuthenticationClient(
    baseUrl: String,
    private val store: AuthTokenStore,
    client: OkHttpClient = OkHttpClient(),
) {
    private val api = Retrofit.Builder()
        .baseUrl(baseUrl)
        .client(client)
        .addConverterFactory(
            comicGraderJson.asConverterFactory("application/json".toMediaType()),
        )
        .build()
        .create(AuthenticationApi::class.java)

    suspend fun login(email: String, password: String, deviceId: String): StoredAuthTokens =
        withContext(Dispatchers.IO) {
            val response = api.login(LoginRequest(email, password, deviceId)).execute()
            val body = response.body()
            check(response.isSuccessful && body != null) { "Login was not accepted" }
            stored(body, fallbackEmail = email)
        }

    /** Saves a sign-in's tokens; a password sign-in and a provider sign-in store them the same way. */
    private fun stored(body: AuthResponse, fallbackEmail: String?): StoredAuthTokens =
        StoredAuthTokens(
            accessToken = body.accessToken,
            refreshToken = body.refreshToken,
            subject = body.user.sub,
            accessExpiresAtEpochSeconds = Instant.now().epochSecond + body.expiresIn,
            email = body.user.email ?: fallbackEmail,
        ).also(store::save)

    /**
     * Sign in with a provider's identity token (M5b contract): POST /api/auth/provider/{provider}. Without
     * [signUp] an unknown person gets [ProviderOutcome.SignUpRequired]; the same token is then sent again with it.
     * A refusal (401, 403 and the rest) throws [AccountRefused] in the server's words.
     */
    suspend fun signInWithProvider(
        provider: String,
        idToken: String,
        nonce: String?,
        deviceId: String,
        signUp: ProviderSignUp? = null,
    ): ProviderOutcome = providerCall {
        api.providerSignIn(provider, ProviderTokenRequest(
            idToken = idToken,
            nonce = nonce,
            deviceId = deviceId,
            inviteCode = signUp?.inviteCode?.trim(),
            acceptedTermsVersion = signUp?.consent?.termsVersion,
            acceptedPrivacyVersion = signUp?.consent?.privacyVersion,
            trainingOptIn = signUp?.consent?.trainingOptIn,
        )).execute()
    }

    /** Redeem the browser hand-off's one-time code with this attempt's verifier (M5b contract). */
    suspend fun redeemHandoff(
        code: String,
        verifier: String,
        deviceId: String,
        signUp: ProviderSignUp? = null,
    ): ProviderOutcome = providerCall {
        api.redeemHandoff(ProviderRedeemRequest(
            code = code,
            verifier = verifier,
            deviceId = deviceId,
            inviteCode = signUp?.inviteCode?.trim(),
            acceptedTermsVersion = signUp?.consent?.termsVersion,
            acceptedPrivacyVersion = signUp?.consent?.privacyVersion,
            trainingOptIn = signUp?.consent?.trainingOptIn,
        )).execute()
    }

    private suspend fun providerCall(send: () -> Response<AuthResponse>): ProviderOutcome =
        withContext(Dispatchers.IO) {
            val response = try {
                send()
            } catch (_: IOException) {
                throw AccountRefused("Sign-in did not reach the server. Check the connection and try again.")
            }
            val body = response.body()
            if (response.isSuccessful && body != null) {
                return@withContext ProviderOutcome.SignedIn(stored(body, fallbackEmail = null))
            }
            val raw = response.errorBody()?.string()
            if (response.code() == 409) {
                val detail = runCatching { comicGraderJson.decodeFromString<SignupRequiredBody>(raw.orEmpty()).detail }
                    .getOrNull()
                if (detail?.code == "signup_required") {
                    return@withContext ProviderOutcome.SignUpRequired(
                        email = detail.email?.takeIf { it.isNotBlank() },
                        message = detail.message?.takeIf { it.isNotBlank() }
                            ?: "There is no account for this sign-in yet. Enter your invite code to create one.",
                    )
                }
            }
            throw AccountRefused(serverWords(raw) ?: "That sign-in was not accepted. Try again.")
        }

    /**
     * Rotates the stored tokens. One refresh at a time in the whole app (15 Nov): the app holds several clients, and a
     * refresh token used twice makes the server sign the phone out. A caller that waited while another refreshed gets
     * the tokens that refresh stored, without asking the server again.
     */
    fun refreshBlocking(): StoredAuthTokens? = store.snapshot()?.let(::refreshBlocking)

    fun refreshBlocking(started: SessionSnapshot): StoredAuthTokens? = synchronized(REFRESH_LOCK) {
        val snapshot = store.snapshot() ?: return null
        if (snapshot.attempt !== started.attempt) return null
        val current = snapshot.tokens
        if (current != started.tokens) return current
        val recent = lastRefresh
        if (recent != null && recent.attempt === started.attempt &&
            System.nanoTime() - recent.atNanos < JUST_REFRESHED_NANOS
        ) {
            return current
        }
        val response = runCatching {
            api.refresh(RefreshRequest(current.refreshToken)).execute()
        }.getOrNull()
        val body = response?.body()
        if (response == null || !response.isSuccessful || body == null) {
            if (response?.code() == 401) store.finishRefresh(started, null) else store.recordRefreshFailure(started)
            return null
        }
        val rotated = current.copy(
            accessToken = body.accessToken,
            refreshToken = body.refreshToken,
            accessExpiresAtEpochSeconds = Instant.now().epochSecond + body.expiresIn,
        )
        if (!store.finishRefresh(started, rotated)) return null
        lastRefresh = RecentRefresh(started.attempt, System.nanoTime())
        rotated
    }

    private class RecentRefresh(val attempt: RefreshAttempt, val atNanos: Long)

    private companion object {
        val REFRESH_LOCK = Any()
        /** Callers that queued behind a refresh within this long take its result instead of refreshing again. */
        const val JUST_REFRESHED_NANOS = 10_000_000_000L
        var lastRefresh: RecentRefresh? = null
    }

    suspend fun logout() = withContext(Dispatchers.IO) {
        val current = store.load()
        if (current != null) runCatching {
            api.logout(LogoutRequest(current.refreshToken)).execute()
        }
        store.clear()
    }
}

class TokenRefreshingAuthenticator(
    private val store: AuthTokenStore,
    private val authClient: AuthenticationClient,
) : okhttp3.Authenticator {
    override fun authenticate(route: okhttp3.Route?, response: okhttp3.Response): Request? {
        if (responseCount(response) >= 2) return null
        val request = response.request
        val origin = request.tag(RefreshAttempt::class.java) ?: return null
        val snapshot = store.snapshot() ?: return null
        if (snapshot.attempt !== origin) return null
        val latest = snapshot.tokens.accessToken
        if (request.header(IdentityProvider.AUTHORIZATION_HEADER) != "Bearer $latest") return retry(request, latest)
        val refreshed = authClient.refreshBlocking(snapshot) ?: return null
        return retry(request, refreshed.accessToken)
    }

    private fun retry(request: Request, accessToken: String): Request =
        request.newBuilder()
            .header(IdentityProvider.AUTHORIZATION_HEADER, "Bearer $accessToken")
            .build()

    private fun responseCount(response: okhttp3.Response): Int {
        var count = 1
        var prior = response.priorResponse
        while (prior != null) {
            count++
            prior = prior.priorResponse
        }
        return count
    }
}
