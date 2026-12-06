package com.comicgrader.app.auth

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import com.comicgrader.app.network.comicGraderJson
import kotlinx.serialization.encodeToString
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Shared by requests issued during a sign-in until a refresh fails. Contains no credentials. */
class RefreshAttempt internal constructor()

class SessionSnapshot internal constructor(val attempt: RefreshAttempt, val tokens: StoredAuthTokens)

abstract class AuthTokenStore {
    private var attempt = RefreshAttempt()

    abstract fun load(): StoredAuthTokens?
    protected abstract fun write(tokens: StoredAuthTokens)
    protected abstract fun erase()

    @Synchronized
    fun snapshot(): SessionSnapshot? = load()?.let { SessionSnapshot(attempt, it) }

    /** Installing a login starts a new session, even when the subject is the same. */
    @Synchronized
    fun save(tokens: StoredAuthTokens) {
        write(tokens)
        attempt = RefreshAttempt()
    }

    @Synchronized
    fun clear() {
        erase()
        attempt = RefreshAttempt()
    }

    /** Already-issued requests share this failure. The next request can try again immediately. */
    @Synchronized
    internal fun recordRefreshFailure(started: SessionSnapshot) {
        if (attempt === started.attempt) attempt = RefreshAttempt()
    }

    @Synchronized
    fun finishRefresh(started: SessionSnapshot, rotated: StoredAuthTokens?): Boolean {
        if (attempt !== started.attempt || load() != started.tokens) return false
        if (rotated == null) clear() else write(rotated)
        return true
    }
}

/**
 * Stores the complete token bundle as one AES-GCM authenticated payload. The
 * encryption key is non-exportable and owned by Android Keystore.
 */
class SecureTokenStore private constructor(context: Context) : AuthTokenStore() {
    private val preferences = context.applicationContext.getSharedPreferences(
        PREFERENCES_NAME,
        Context.MODE_PRIVATE,
    )

    @Synchronized
    override fun load(): StoredAuthTokens? {
        val iv = preferences.getString(KEY_IV, null) ?: return null
        val payload = preferences.getString(KEY_PAYLOAD, null) ?: return null
        return runCatching {
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(
                Cipher.DECRYPT_MODE,
                secretKey(),
                GCMParameterSpec(TAG_LENGTH_BITS, Base64.decode(iv, Base64.NO_WRAP)),
            )
            val plaintext = cipher.doFinal(Base64.decode(payload, Base64.NO_WRAP))
            comicGraderJson.decodeFromString<StoredAuthTokens>(plaintext.decodeToString())
        }.getOrElse {
            clear()
            null
        }
    }

    override fun write(tokens: StoredAuthTokens) {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, secretKey())
        val plaintext = comicGraderJson.encodeToString(tokens).encodeToByteArray()
        val encrypted = cipher.doFinal(plaintext)
        check(
            preferences.edit()
                .putString(KEY_IV, Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
                .putString(KEY_PAYLOAD, Base64.encodeToString(encrypted, Base64.NO_WRAP))
                .commit(),
        ) { "Unable to persist authentication credentials" }
    }

    override fun erase() {
        preferences.edit().remove(KEY_IV).remove(KEY_PAYLOAD).commit()
    }

    private fun secretKey(): SecretKey {
        val keyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        (keyStore.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }

        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        generator.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    companion object {
        private const val PREFERENCES_NAME = "secure_auth_tokens"
        private const val KEY_ALIAS = "comic_grader_beta_auth_v1"
        private const val KEY_IV = "iv"
        private const val KEY_PAYLOAD = "payload"
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
        private const val TRANSFORMATION = "AES/GCM/NoPadding"
        private const val TAG_LENGTH_BITS = 128

        @Volatile
        private var instance: SecureTokenStore? = null

        fun fromContext(context: Context): SecureTokenStore =
            instance ?: synchronized(this) {
                instance ?: SecureTokenStore(context).also { instance = it }
            }
    }
}

class InMemoryAuthTokenStore(initial: StoredAuthTokens? = null) : AuthTokenStore() {
    @Volatile
    private var tokens = initial

    override fun load(): StoredAuthTokens? = tokens
    override fun write(tokens: StoredAuthTokens) {
        this.tokens = tokens
    }
    override fun erase() {
        tokens = null
    }
}
