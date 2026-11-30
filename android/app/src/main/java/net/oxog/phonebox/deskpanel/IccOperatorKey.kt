package net.oxog.phonebox.deskpanel

import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import android.util.Log
import androidx.annotation.RequiresApi
import org.json.JSONObject
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.Signature
import java.security.spec.ECGenParameterSpec

internal const val ICC_OPERATOR_LOG_TAG = "IccOperator"

@RequiresApi(Build.VERSION_CODES.R)
internal object IccOperatorKey {
    private const val alias = "icc-operator-v1"
    private val lock = Any()
    private fun keys(): KeyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    fun enrollment(): String = synchronized(lock) {
        val store = keys()
        if (!store.containsAlias(alias)) {
            KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore").apply {
                initialize(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
                    .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
                    .setDigests(KeyProperties.DIGEST_SHA256)
                    .setUserAuthenticationRequired(true)
                    .setUserAuthenticationParameters(120, KeyProperties.AUTH_DEVICE_CREDENTIAL)
                    .build())
                generateKeyPair()
            }
        }
        Base64.encodeToString(keys().getCertificate(alias).publicKey.encoded, Base64.NO_WRAP)
    }

    fun exchange(link: AgentLink, pc: AgentLink.Pc, request: ByteArray?): Pair<Int, String> = synchronized(lock) {
        val key = keys().getEntry(alias, null) as? KeyStore.PrivateKeyEntry ?: return 412 to ""
        val device = digest(key.certificate.publicKey.encoded)
        val challenge = link.iccOperatorExchange(pc, "GET", true, null, mapOf("X-ICC-Device" to device))
        val envelope = challenge.body.use { it.readNBytesCompat(512).toString(Charsets.UTF_8) }
        Log.i(ICC_OPERATOR_LOG_TAG, "challenge HTTP " + challenge.code)
        if (challenge.code != 200) return challenge.code to ""
        val nonce = JSONObject(envelope).getString("nonce")
        require(nonce.matches(Regex("[a-f0-9]{48}")))
        val method = if (request == null) "GET" else "POST"
        val message = "icc-operator-v1\n$nonce\n$method\n/api/icc-control/operations\n${digest(request ?: ByteArray(0))}"
        val signature = Signature.getInstance("SHA256withECDSA").apply {
            initSign(key.privateKey)
            update(message.toByteArray(Charsets.UTF_8))
        }.sign()
        Log.i(ICC_OPERATOR_LOG_TAG, "keystore signature created for " + method)
        val reply = link.iccOperatorExchange(pc, method, false, request, mapOf(
            "X-ICC-Device" to device, "X-ICC-Nonce" to nonce,
            "X-ICC-Signature" to Base64.encodeToString(signature, Base64.NO_WRAP),
            "X-ICC-Features" to "confirm-v1",
        ))
        return reply.body.use {
            val response = it.readNBytesCompat(512 * 1024).toString(Charsets.UTF_8)
            Log.i(ICC_OPERATOR_LOG_TAG, "operations " + method + " HTTP " + reply.code)
            reply.code to response
        }
    }

    // Only native UI uses this typed route. No arbitrary signing primitive is exposed to JavaScript.
    fun codex(link: AgentLink, pc: AgentLink.Pc, node: String, epoch: String?, id: String,
              method: String, params: JSONObject): JSONObject = synchronized(lock) {
        val key = keys().getEntry(alias, null) as? KeyStore.PrivateKeyEntry ?: error("Operator key missing")
        val device = digest(key.certificate.publicKey.encoded)
        val now = System.currentTimeMillis() / 1000
        val raw = JSONObject().put("v", 1).put("id", id).put("device", device).put("node", node)
            .put("epoch", epoch ?: JSONObject.NULL).put("method", method).put("params", params)
            .put("issued", now).put("expires", now + 60).toString().toByteArray(Charsets.UTF_8)
        fun sign(value: ByteArray) = Base64.encodeToString(Signature.getInstance("SHA256withECDSA").apply {
            initSign(key.privateKey); update(value)
        }.sign(), Base64.NO_WRAP)
        val proof = JSONObject().put("body", Base64.encodeToString(raw, Base64.NO_WRAP))
            .put("signature", sign("icc-codex-v1\n".toByteArray(Charsets.UTF_8) + raw))
            .toString().toByteArray(Charsets.UTF_8)
        val challenge = link.iccOperatorExchange(pc, "GET", true, null, mapOf("X-ICC-Device" to device))
        val envelope = challenge.body.use { it.readNBytesCompat(512).toString(Charsets.UTF_8) }
        check(challenge.code == 200) { "Challenge HTTP " + challenge.code }
        val nonce = JSONObject(envelope).getString("nonce")
        require(nonce.matches(Regex("[a-f0-9]{48}")))
        val outer = "icc-operator-v1\n" + nonce + "\nPOST\n/api/icc-codex/request\n" + digest(proof)
        val reply = link.iccOperatorExchange(pc, "POST", false, proof, mapOf(
            "X-ICC-Device" to device, "X-ICC-Nonce" to nonce,
            "X-ICC-Signature" to sign(outer.toByteArray(Charsets.UTF_8))), codex = true)
        val body = reply.body.use { it.readNBytesCompat(262144).toString(Charsets.UTF_8) }
        check(reply.code == 200) { "Codex HTTP " + reply.code }
        val result = JSONObject(body)
        check(result.optBoolean("ok")) { "Dispatcher rejected request" }
        result.getJSONObject("data")
    }

    private fun digest(bytes: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(bytes)
        .joinToString("") { "%02x".format(java.util.Locale.ROOT, it.toInt() and 0xff) }

    private fun java.io.InputStream.readNBytesCompat(limit: Int): ByteArray {
        val output = java.io.ByteArrayOutputStream()
        val buffer = ByteArray(4096)
        while (true) {
            val count = read(buffer)
            if (count < 0) return output.toByteArray()
            if (output.size() + count > limit) throw java.io.IOException("ICC reply is too large")
            output.write(buffer, 0, count)
        }
    }
}
