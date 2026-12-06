package com.comicgrader.app.auth

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import com.comicgrader.app.MainActivity

/**
 * Receives the hand-off page's return address (`<applicationId>://signin?code=...`, M5b) and passes it to the
 * MainActivity that opened the Custom Tab, closing the tab on the way. The MainActivity keeps the verifier for the
 * attempt; this activity holds nothing and shows nothing.
 */
class ProviderReturnActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        startActivity(
            Intent(this, MainActivity::class.java)
                .setData(intent?.data)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP),
        )
        finish()
    }
}
