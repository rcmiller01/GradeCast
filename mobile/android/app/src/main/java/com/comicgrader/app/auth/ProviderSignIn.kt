package com.comicgrader.app.auth

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/** The providers the server may turn on (M5b contract); their names are the route's `{provider}`. */
object Providers {
    const val GOOGLE = "google"
    const val APPLE = "apple"
}

/**
 * POST /api/auth/provider/{google|apple} (M5b contract): an identity token from the provider. The sign-up fields
 * stay null until the server has answered 409 `signup_required`; then the same token goes again with them.
 */
@Serializable
data class ProviderTokenRequest(
    @SerialName("id_token") val idToken: String,
    val nonce: String?,
    @SerialName("device_id") val deviceId: String,
    @SerialName("client_type") val clientType: String = "android",
    @SerialName("invite_code") val inviteCode: String? = null,
    @SerialName("accepted_terms_version") val acceptedTermsVersion: String? = null,
    @SerialName("accepted_privacy_version") val acceptedPrivacyVersion: String? = null,
    @SerialName("training_opt_in") val trainingOptIn: Boolean? = null,
    @SerialName("given_name") val givenName: String? = null,
    @SerialName("family_name") val familyName: String? = null,
)

/** POST /api/auth/provider/redeem (M5b contract): the hand-off's one-time code and this attempt's verifier. */
@Serializable
data class ProviderRedeemRequest(
    val code: String,
    val verifier: String,
    @SerialName("device_id") val deviceId: String,
    @SerialName("client_type") val clientType: String = "android",
    @SerialName("invite_code") val inviteCode: String? = null,
    @SerialName("accepted_terms_version") val acceptedTermsVersion: String? = null,
    @SerialName("accepted_privacy_version") val acceptedPrivacyVersion: String? = null,
    @SerialName("training_opt_in") val trainingOptIn: Boolean? = null,
)

/** What a new provider account agrees to, sent with the same token or code after 409 `signup_required`. */
data class ProviderSignUp(val inviteCode: String, val consent: SignUpConsent)

/** The answer to a provider sign-in: signed in (tokens stored), or the server wants the sign-up step first. */
sealed interface ProviderOutcome {
    data class SignedIn(val tokens: StoredAuthTokens) : ProviderOutcome

    /** 409 `signup_required`: no account yet. [email] is the token's address when it carried one. */
    data class SignUpRequired(val email: String?, val message: String) : ProviderOutcome
}

/**
 * One provider sign-in waiting on the sign-up step, held only in memory: the Google token and its nonce, or the
 * hand-off code and its verifier. Sent again unchanged with the invite code and the terms.
 */
sealed interface ProviderAttempt {
    data class Google(val idToken: String, val nonce: String) : ProviderAttempt
    data class Handoff(val code: String, val verifier: String) : ProviderAttempt
}

@Serializable
internal data class SignupRequiredDetail(
    val code: String? = null,
    val message: String? = null,
    val email: String? = null,
)

@Serializable
internal data class SignupRequiredBody(val detail: SignupRequiredDetail? = null)
