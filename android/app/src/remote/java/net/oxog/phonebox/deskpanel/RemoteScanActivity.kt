package net.oxog.phonebox.deskpanel

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import com.google.zxing.integration.android.IntentIntegrator

@Suppress("DEPRECATION")
class RemoteScanActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (savedInstanceState == null) {
            IntentIntegrator(this)
                .setDesiredBarcodeFormats(IntentIntegrator.QR_CODE)
                .setPrompt(getString(R.string.remote_scan_prompt))
                .setBeepEnabled(false)
                .initiateScan()
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        val scanned = IntentIntegrator.parseActivityResult(requestCode, resultCode, data)
        if (scanned == null) {
            super.onActivityResult(requestCode, resultCode, data)
            return
        }
        scanned.contents?.let { setResult(RESULT_OK, Intent().putExtra("phonebox-pair-text", it)) }
        finish()
    }
}
