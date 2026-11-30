package net.oxog.phonebox.deskpanel

import android.content.Context
import android.util.AtomicFile
import org.json.JSONObject
import java.io.File
import java.io.FileNotFoundException
import java.security.MessageDigest

internal data class CodexReceipt(val id: String, val method: String) {
    companion object {
        val mutations = setOf("new","send","steer","interrupt","decision")
    }
    init { require(id.matches(Regex("[A-Za-z0-9_-]{1,128}")) && method in mutations) }
}

/** Only routing metadata, no prompt, keys, command, approval card or output. */
internal data class CodexCheckpoint(
    val node: String, val epoch: String, val project: String?, val thread: String?,
    val turn: String?, val active: Boolean, val uncertain: Boolean, val pending: CodexReceipt?,
) {
    init {
        val id = Regex("[A-Za-z0-9_-]{1,128}")
        require(node.matches(id) && epoch.matches(Regex("[a-f0-9]{32}")))
        require(listOfNotNull(project,thread,turn).all { it.matches(id) })
        require(thread == null || project != null)
        require(turn == null || thread != null)
        require(!active || turn != null)
    }
    fun json(): JSONObject = JSONObject().put("v",1).put("node",node).put("epoch",epoch)
        .put("project",project ?: JSONObject.NULL).put("thread",thread ?: JSONObject.NULL)
        .put("turn",turn ?: JSONObject.NULL).put("active",active).put("uncertain",uncertain)
        .put("pending",pending?.let { JSONObject().put("id",it.id).put("method",it.method) } ?: JSONObject.NULL)

    companion object {
        fun parse(q: JSONObject): CodexCheckpoint {
            require(q.keys().asSequence().toSet() == setOf("v","node","epoch","project","thread","turn","active","uncertain","pending"))
            require(q.get("v") == 1)
            fun optional(k: String) = if (q.isNull(k)) null else q.get(k) as String
            val pending = if (q.isNull("pending")) null else q.getJSONObject("pending").let {
                require(it.keys().asSequence().toSet() == setOf("id","method"))
                CodexReceipt(it.get("id") as String,it.get("method") as String)
            }
            return CodexCheckpoint(q.get("node") as String,q.get("epoch") as String,optional("project"),
                optional("thread"),optional("turn"),q.get("active") as Boolean,q.get("uncertain") as Boolean,pending)
        }
    }
}

/** App-private no-backup directory; atomic write before network submission. Fail closed on corruption. */
internal class CodexCheckpointStore(context: Context, pairing: String) {
    private val name = MessageDigest.getInstance("SHA-256").digest(pairing.toByteArray(Charsets.UTF_8))
        .joinToString("") { "%02x".format(java.util.Locale.ROOT,it.toInt() and 255) }
    private val file = AtomicFile(File(context.noBackupFilesDir,"icc-codex-$name.json"))
    fun load(): CodexCheckpoint? {
        val data = try { file.openRead().use {
            val b = ByteArray(4097)
            var size = 0
            while (size < b.size) {
                val n = it.read(b,size,b.size-size)
                if (n < 0) break
                size += n
            }
            require(size in 1..4096)
            b.copyOf(size)
        } } catch (e: FileNotFoundException) {
            if (file.baseFile.exists() || File(file.baseFile.path+".bak").exists()) throw e
            return null
        }
        return CodexCheckpoint.parse(JSONObject(data.toString(Charsets.UTF_8)))
    }
    fun save(checkpoint: CodexCheckpoint) {
        val bytes = checkpoint.json().toString().toByteArray(Charsets.UTF_8)
        require(bytes.size <= 4096)
        val out = file.startWrite()
        try {
            out.write(bytes)
            out.fd.sync()
            file.finishWrite(out)
        } catch (e: Exception) {
            file.failWrite(out)
            throw e
        }
        check(load() == checkpoint) { "Checkpoint readback mismatch" }
    }
    fun clearIdle() {
        val old = load() ?: return
        check(!old.active && !old.uncertain && old.pending == null)
        file.delete()
        check(load() == null)
    }
}
