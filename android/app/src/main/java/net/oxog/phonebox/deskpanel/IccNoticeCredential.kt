package net.oxog.phonebox.deskpanel

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** A revocable notification-only capability, encrypted independently of operator keys. */
@androidx.annotation.RequiresApi(android.os.Build.VERSION_CODES.M)
internal object IccNoticeCredential {
    private const val ALIAS = "icc-notice-capability-v1"
    fun valid(token: String) = token.matches(Regex("[a-f0-9]{64}"))
    private fun key(create: Boolean): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val existing = ks.getKey(ALIAS,null)
        if (existing is SecretKey) return existing
        check(create && existing == null)
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES,"AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder(ALIAS,KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256).setUserAuthenticationRequired(false).build())
        }.generateKey()
    }
    fun seal(token: String, binding: String): String {
        require(valid(token))
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE,key(true))
        cipher.updateAAD(binding.toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(cipher.iv + cipher.doFinal(token.toByteArray(Charsets.US_ASCII)),Base64.NO_WRAP)
    }
    fun open(value: String, binding: String): String {
        require(value.length <= 160)
        val raw = Base64.decode(value,Base64.NO_WRAP)
        require(raw.size == 92)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE,key(false),GCMParameterSpec(128,raw.copyOfRange(0,12)))
        cipher.updateAAD(binding.toByteArray(Charsets.UTF_8))
        return String(cipher.doFinal(raw.copyOfRange(12,raw.size)),Charsets.US_ASCII).also { require(valid(it)) }
    }
}

internal object IccNoticeReply {
    data class Value(val cursor: Long,val count: Int)
    fun parse(body: String, after: Long?): Value {
        require(body.length <= 1024)
        val q = JSONObject(body)
        require(q.keys().asSequence().toSet() == setOf("schema","cursor","count","complete"))
        require(q.opt("schema") == 1 && q.opt("complete") == false)
        val cursor = q.get("cursor"); val count = q.get("count")
        require(cursor is Int || cursor is Long)
        require(count is Int)
        val n = (cursor as Number).toLong()
        require(n in 0..9007199254740991L && count in 0..20000)
        require(if (after == null) count == 0 else n >= after && (count == 0 || n > after))
        return Value(n,count)
    }
}
