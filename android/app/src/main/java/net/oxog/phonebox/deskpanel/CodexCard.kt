package net.oxog.phonebox.deskpanel

import org.json.JSONObject
import java.security.MessageDigest

internal object CodexCard {
    val fields = listOf("approval","thread","turn","item","action","command","cwd","reason","can_accept")
    // Python json.dumps(ensure_ascii=False,separators=(',',':')) for fixed strings/null/bool.
    private fun quote(s: String): String = buildString {
        append('"')
        for (c in s) when (c) {
            '"' -> append("\\\"")
            '\\' -> append("\\\\")
            '\b' -> append("\\b")
            '\u000c' -> append("\\f")
            '\n' -> append("\\n")
            '\r' -> append("\\r")
            '\t' -> append("\\t")
            else -> if (c.code < 32) append("\\u" + c.code.toString(16).padStart(4,'0')) else append(c)
        }
        append('"')
    }
    fun canonical(card: JSONObject): String = fields.joinToString(",", "[", "]") { k ->
        require(card.has(k))
        val v = card.get(k)
        when {
            v === JSONObject.NULL && k in listOf("command","cwd","reason") -> "null"
            v is Boolean && k == "can_accept" -> v.toString()
            v is String && k != "can_accept" -> quote(v)
            else -> error("Invalid approval card")
        }
    }
    fun hash(card: JSONObject): String = MessageDigest.getInstance("SHA-256")
        .digest(canonical(card).toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(java.util.Locale.ROOT,it.toInt() and 255) }
    fun acceptable(card: JSONObject): Boolean {
        if (!card.optBoolean("can_accept") || card.optString("action") != "item/commandExecution/requestApproval") return false
        if (card.isNull("command") || card.isNull("cwd") || card.optString("command").isEmpty() || card.optString("cwd").isEmpty()) return false
        return fields.all { k ->
            val s = card.opt(k)
            s !is String || s.none { c -> (Character.isISOControl(c) && c !in "\n\t") || Character.getType(c) == Character.FORMAT.toInt() }
        }
    }
}
