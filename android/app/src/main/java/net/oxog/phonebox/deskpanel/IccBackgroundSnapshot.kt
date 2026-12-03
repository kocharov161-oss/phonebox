package net.oxog.phonebox.deskpanel

import org.json.JSONObject

/** Only already-published dashboard observations; no administrative or Codex data. */
internal object IccBackgroundSnapshot {
    const val MAX_CHECKS = 2048
    private val id = Regex("[a-z0-9][a-z0-9-]{0,38}")
    private val unit = Regex("[A-Za-z0-9@_.-]{1,128}\\.service")
    private val faults = setOf("unreachable","http-error","timeout","auth","identity")
    data class Delta(val states: Map<String,String>, val newFaults: Int)

    fun read(reply: JSONObject): Map<String,String?> {
        // The native RemoteMonitoringView removes its dashboard when its source expires.
        val dashboard = reply.getJSONObject("dashboard")
        val nodes = dashboard.getJSONArray("nodes")
        val sites = dashboard.getJSONArray("sites")
        require(nodes.length() + sites.length() <= 40)
        val observations = linkedMapOf<String,String?>()
        val targets = mutableSetOf<String>()
        fun add(key: String, state: String?) {
            require(!observations.containsKey(key) && observations.size < MAX_CHECKS)
            observations[key] = state
        }
        fun availability(item: JSONObject): String? {
            val state = item.getString("state")
            return state.takeIf { it == "ok" || it in faults }
        }
        fun target(item: JSONObject): String {
            val value = item.getString("id")
            require(id.matches(value) && targets.add(value))
            return value
        }
        for (i in 0 until nodes.length()) {
            val node = nodes.getJSONObject(i)
            val name = target(node)
            // Pending/disabled nodes are never alarmed.
            if (node.opt("active") != true) continue
            val state = availability(node)
            add("node:$name:availability",state)
            val services = node.optJSONArray("services")
            if (services != null) {
                require(services.length() <= 256)
                for (j in 0 until services.length()) {
                    val service = services.getJSONObject(j)
                    val serviceName = service.getString("name")
                    if (!unit.matches(serviceName)) continue // excludes generated Docker display labels
                    val up = service.opt("up")
                    val value = if (state == "ok" && up is Number) when (up.toDouble()) {
                        1.0 -> "ok"
                        0.0 -> "inactive"
                        else -> null
                    } else null
                    add("node:$name:service:$serviceName",value)
                }
            }
            val backup = node.optJSONObject("backup")
            if (backup != null) {
                val readable = backup.opt("readable")
                val value = if (state == "ok" && readable is Number) when (readable.toDouble()) {
                    1.0 -> "ok"
                    0.0 -> "unreadable"
                    else -> null
                } else null
                add("node:$name:backup",value)
            }
        }
        for (i in 0 until sites.length()) {
            val site = sites.getJSONObject(i)
            add("site:"+target(site)+":availability",availability(site))
        }
        return observations
    }

    /** Unknown and missing observations cannot mark a check recovered. An
     * initial known sample establishes a baseline without replaying old faults. */
    fun advance(previous: Map<String,String>, observed: Map<String,String?>): Delta {
        require(previous.size <= MAX_CHECKS && observed.size <= MAX_CHECKS)
        val next = linkedMapOf<String,String>()
        var count = 0
        for ((key,state) in observed) {
            val old = previous[key]
            if (state == null) {
                if (old != null) next[key] = old
            } else {
                if (old != null && old != state && state != "ok") count++
                next[key] = state
            }
        }
        // Removed checks are dropped, not reported as recovered; re-added
        // checks establish a fresh baseline.
        return Delta(next,count)
    }

    fun restore(text: String): Map<String,String> {
        require(text.length <= 512 * 1024)
        val obj = JSONObject(text)
        val result = linkedMapOf<String,String>()
        for (key in obj.keys()) {
            val state = obj.getString(key)
            require(result.size < MAX_CHECKS && key.length <= 200 &&
                state in faults + setOf("ok","inactive","unreadable"))
            result[key] = state
        }
        return result
    }
}
