package com.comicgrader.app.auth

import com.comicgrader.app.network.comicGraderJson
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import retrofit2.Call
import retrofit2.Response
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.POST
import retrofit2.http.PUT
import java.io.IOException
import java.time.Instant

/**
 * The account calls besides sign-in (alpha plan M4.1; gaps G3, G4 and G18), against the same routes the
 * web uses (`impressable-node/app/api/auth.py`, `routes_account_settings.py`). The edge passes each of
 * them to the capture host.
 *
 * Sign-up gives no tokens: the server emails a link that is followed on the web, then the person signs
 * in here. Calls that need the signed-in account send its token themselves, refreshing it first when it
 * has run out, so a wrong password on deletion is never mistaken for an expired sign-in and retried.
 */
interface AccountApi {
    @POST("api/auth/register")
    fun register(@Body request: RegisterRequest): Call<RegisterOutcome>

    @GET("api/auth/legal")
    fun legal(): Call<LegalDocuments>

    @GET("api/auth/legal/{name}")
    fun legalDocument(@retrofit2.http.Path("name") name: String): Call<LegalDocumentText>

    @GET("api/auth/status")
    fun status(): Call<AuthStatus>

    @POST("api/auth/password-reset/request")
    fun requestPasswordReset(@Body request: EmailRequest): Call<MessageResponse>

    @POST("api/auth/resend-verification")
    fun resendVerification(@Body request: EmailRequest): Call<MessageResponse>

    @POST("api/auth/logout-all")
    fun logoutAll(@Header("Authorization") bearer: String): Call<MessageResponse>

    @POST("api/auth/delete-account")
    fun deleteAccount(@Header("Authorization") bearer: String, @Body request: DeleteAccountRequest): Call<MessageResponse>

    // The same route for an account made through Google or Apple, which has no password (M5b).
    @POST("api/auth/delete-account")
    fun deleteAccountConfirmed(@Header("Authorization") bearer: String, @Body request: ConfirmDeletionRequest): Call<MessageResponse>

    @GET("api/auth/me")
    fun me(@Header("Authorization") bearer: String?): Call<AccountProfile>

    // A null bearer sends no header of its own: the app's signed-in client supplies the identity.
    @GET("account-settings/entitlement")
    fun entitlement(@Header("Authorization") bearer: String?): Call<Entitlement>

    @GET("account-settings/result-email")
    fun resultEmail(@Header("Authorization") bearer: String?): Call<ResultEmailChoice>

    @PUT("account-settings/result-email")
    fun setResultEmail(@Header("Authorization") bearer: String?, @Body request: ResultEmailUpdate): Call<ResultEmailChoice>
}

/** What a person agreed to when signing up: the versions of the two documents they read, and the training choice. */
data class SignUpConsent(
    val termsVersion: String,
    val privacyVersion: String,
    val trainingOptIn: Boolean = false,
)

/** The server said no, or could not be reached; [message] is what to show, in the server's words when it gave any. */
class AccountRefused(message: String) : Exception(message)

class AccountClient(
    baseUrl: String,
    private val store: AuthTokenStore,
    client: OkHttpClient = OkHttpClient(),
    /** Gets a fresh access token when the stored one has run out (AuthenticationClient.refreshBlocking). */
    private val refresh: (SessionSnapshot) -> StoredAuthTokens? = { null },
    /**
     * The app's own signed-in client, for the plan and the email choice: it adds whichever identity the build
     * uses (a token, or a debug build's development identity) and refreshes an expired token itself.
     * Deletion and sign-out everywhere never use it, so a wrong password is not retried as an expired sign-in.
     */
    signedIn: OkHttpClient? = null,
) {
    private val api = api(baseUrl, client)
    private val signedInApi = signedIn?.let { api(baseUrl, it) }

    private fun api(baseUrl: String, client: OkHttpClient): AccountApi = Retrofit.Builder()
        .baseUrl(baseUrl)
        .client(client)
        .addConverterFactory(comicGraderJson.asConverterFactory("application/json".toMediaType()))
        .build()
        .create(AccountApi::class.java)

    /** The API and the header for an ordinary signed-in call: the app's client when given, else the stored token. */
    private fun settings(): Pair<AccountApi, String?> = signedInApi?.let { it to null } ?: (api to bearer())

    suspend fun register(email: String, password: String, code: String, consent: SignUpConsent): RegisterOutcome =
        call("The account was not created.") {
            api.register(RegisterRequest(email.trim(), password, code.trim(), consent.termsVersion,
                consent.privacyVersion, consent.trainingOptIn)).execute()
        }

    suspend fun legal(): LegalDocuments = call("The terms could not be loaded.") { api.legal().execute() }

    suspend fun legalDocument(name: String): LegalDocumentText =
        call("The document could not be loaded.") { api.legalDocument(name).execute() }

    /** Where to write for help, shown on the sign-in screen as on the web; null when none is set or the server is out of reach. */
    suspend fun supportEmail(): String? = status().supportEmail

    /**
     * The sign-in screen's settings: the help address and which of Google and Apple are on (M5b). A server that
     * cannot be reached, or one older than M5b, turns both providers off; nothing about them is compiled in.
     */
    suspend fun status(): AuthStatus =
        runCatching { call("") { api.status().execute() } }.getOrNull()
            ?.let { it.copy(supportEmail = it.supportEmail?.takeIf(String::isNotBlank)) }
            ?: AuthStatus()

    suspend fun requestPasswordReset(email: String): String =
        call("The reset link was not sent.") { api.requestPasswordReset(EmailRequest(email.trim())).execute() }.message

    suspend fun resendVerification(email: String): String =
        call("The link was not sent again.") { api.resendVerification(EmailRequest(email.trim())).execute() }.message

    /** Ends every sign-in of the account, this phone's included. The phone forgets its tokens only once the server agreed. */
    suspend fun signOutEverywhere(): String {
        val answer = call("Could not sign out everywhere.") { api.logoutAll(bearer()).execute() }
        store.clear()
        return answer.message
    }

    /** Deletes the account and everything in it. A wrong password keeps the account and its sign-in. */
    suspend fun deleteAccount(password: String): String {
        val answer = call("The account was not deleted.") {
            api.deleteAccount(bearer(), DeleteAccountRequest(password)).execute()
        }
        store.clear()
        return answer.message
    }

    /**
     * Deletes an account that has no password (made through Google or Apple, M5b): the person typed DELETE.
     * A refusal keeps the account and its sign-in, as a wrong password does.
     */
    suspend fun deleteAccountConfirmed(): String {
        val answer = call("The account was not deleted.") {
            api.deleteAccountConfirmed(bearer(), ConfirmDeletionRequest("DELETE")).execute()
        }
        store.clear()
        return answer.message
    }

    /**
     * Whether the account has a password (GET /api/auth/me `has_password`), which decides how deletion is
     * confirmed. A server that leaves the field out, or cannot be reached, asks for the password as before.
     */
    suspend fun hasPassword(): Boolean = runCatching {
        call("") {
            val (via, bearer) = settings()
            via.me(bearer).execute()
        }.hasPassword
    }.getOrDefault(true)

    suspend fun entitlement(): Entitlement = call("Your plan could not be loaded.") {
        val (via, bearer) = settings()
        via.entitlement(bearer).execute()
    }

    suspend fun resultEmail(): ResultEmailChoice = call("The email setting could not be loaded.") {
        val (via, bearer) = settings()
        via.resultEmail(bearer).execute()
    }

    suspend fun setResultEmail(enabled: Boolean): ResultEmailChoice = call("The email setting was not saved.") {
        val (via, bearer) = settings()
        via.setResultEmail(bearer, ResultEmailUpdate(enabled)).execute()
    }

    private fun bearer(): String {
        val snapshot = store.snapshot() ?: throw AccountRefused("You are signed out. Sign in again.")
        var tokens = snapshot.tokens
        if (tokens.accessExpiresAtEpochSeconds <= Instant.now().epochSecond + 30) {
            tokens = refresh(snapshot) ?: throw AccountRefused("Your sign-in has expired. Sign in again.")
        }
        return "Bearer ${tokens.accessToken}"
    }

    private suspend fun <T> call(fallback: String, send: () -> Response<T>): T = withContext(Dispatchers.IO) {
        val response = try {
            send()
        } catch (refusal: AccountRefused) {
            throw refusal
        } catch (_: IOException) {
            throw AccountRefused("$fallback Check the connection and try again.")
        }
        val body = response.body()
        if (response.isSuccessful && body != null) return@withContext body
        throw AccountRefused(serverWords(response.errorBody()?.string()) ?: fallback)
    }
}

/** `{"detail": {"code", "message"}}` or `{"detail": "..."}`; anything else (a proxy's page) is not shown. */
internal fun serverWords(raw: String?): String? {
    val detail = runCatching { (comicGraderJson.parseToJsonElement(raw.orEmpty()) as JsonObject)["detail"] }
        .getOrNull() ?: return null
    val text = when (detail) {
        is JsonPrimitive -> detail.takeIf { it.isString }?.content
        is JsonObject -> (detail["message"] as? JsonPrimitive)?.content
        else -> null
    }
    return text?.trim()?.takeIf { it.isNotEmpty() }
}

@Serializable
data class RegisterRequest(
    val email: String,
    val password: String,
    @SerialName("invite_code") val inviteCode: String,
    @SerialName("accepted_terms_version") val acceptedTermsVersion: String,
    @SerialName("accepted_privacy_version") val acceptedPrivacyVersion: String,
    @SerialName("training_opt_in") val trainingOptIn: Boolean,
)

@Serializable
data class RegisterOutcome(
    @SerialName("verification_required") val verificationRequired: Boolean = false,
    val message: String? = null,
)

@Serializable
data class LegalDocument(
    val name: String,
    val title: String,
    val version: String,
    val status: String = "",
)

/** The Terms of Use and the Privacy Notice in force. [ready] is false while either is still a draft: sign-up is not open. */
@Serializable
data class LegalDocuments(
    val ready: Boolean = false,
    val documents: List<LegalDocument> = emptyList(),
) {
    fun version(name: String): String? = documents.firstOrNull { it.name == name }?.version
}

@Serializable
data class LegalDocumentText(val name: String = "", val title: String = "", val version: String = "", val text: String = "")

@Serializable
data class AuthStatus(
    @SerialName("support_email") val supportEmail: String? = null,
    val providers: AuthProviders? = null,
) {
    /** The Google web client id to ask Credential Manager for (its `serverClientId`), or null when Google is off. */
    fun googleClientId(): String? =
        providers?.google?.takeIf { it.enabled }?.clientId?.trim()?.takeIf { it.isNotEmpty() }

    /** Sign in with Apple, through the browser hand-off. */
    fun appleEnabled(): Boolean = providers?.apple?.enabled == true
}

/** `providers` in GET /api/auth/status (M5b contract). A provider the server leaves out is off. */
@Serializable
data class AuthProviders(
    val google: GoogleProviderSettings? = null,
    val apple: AppleProviderSettings? = null,
)

@Serializable
data class GoogleProviderSettings(
    val enabled: Boolean = false,
    @SerialName("client_id") val clientId: String? = null,
)

@Serializable
data class AppleProviderSettings(
    val enabled: Boolean = false,
    @SerialName("services_id") val servicesId: String? = null,
    @SerialName("redirect_uri") val redirectUri: String? = null,
)

@Serializable
data class EmailRequest(val email: String)

@Serializable
data class DeleteAccountRequest(val password: String)

@Serializable
data class ConfirmDeletionRequest(val confirm: String)

/** The part of GET /api/auth/me the app reads. `has_password` is false for a Google or Apple account. */
@Serializable
data class AccountProfile(
    val email: String? = null,
    @SerialName("has_password") val hasPassword: Boolean = true,
)

@Serializable
data class MessageResponse(val message: String = "")

@Serializable
data class HostedBooks(val granted: Int = 0, val used: Int = 0, val remaining: Int = 0)

@Serializable
data class OwnKeyStatus(
    val configured: Boolean = false,
    val suffix: String? = null,
    val usable: Boolean = false,
    val message: String? = null,
)

@Serializable
data class NextBook(
    @SerialName("paid_by") val paidBy: String = "",
    val reason: String? = null,
)

/** The caller's plan (GET /account-settings/entitlement): tier, included books left, and the account's own model key. */
@Serializable
data class Entitlement(
    val tier: String = "",
    @SerialName("tier_expires_at") val tierExpiresAt: String? = null,
    val operator: Boolean = false,
    @SerialName("hosted_books") val hostedBooks: HostedBooks? = null,
    @SerialName("own_key") val ownKey: OwnKeyStatus? = null,
    @SerialName("next_book") val nextBook: NextBook? = null,
)

/** Whether this account is emailed when a comic is ready, and whether the server sends such emails at all. */
@Serializable
data class ResultEmailChoice(val enabled: Boolean = true, val available: Boolean = false)

@Serializable
data class ResultEmailUpdate(val enabled: Boolean)
