package net.oxog.phonebox.deskpanel

import org.json.JSONObject

/**
 * Session-local notification watermarks. Called on the main thread only.
 * An initial snapshot is a baseline, not a notification backlog. Failed or
 * incomplete observations never clear the baseline. No approval action here.
 */
internal class IccSessionAlerts {
    private var alerts: Set<String>? = null
    private var codexNode: String? = null
    private var sequence: Long? = null

    fun reset() {
        alerts = null; codexNode = null; sequence = null
    }

    fun infrastructure(reply: JSONObject): Int? {
        // Reuse the same bounded schema checks as the display.
        IccEventCenter.infrastructure(reply)
        val center = reply.getJSONObject("event_center")
        if (center.getJSONObject("monitor").getString("state") != "fresh") return null
        val rows = center.getJSONArray("alerts")
        if (center.getInt("alerts_total") != rows.length()) return null
        val current = mutableSetOf<String>()
        val seen = mutableSetOf<String>()
        for (i in 0 until rows.length()) {
            val item = rows.getJSONObject(i)
            val id = item.getString("id")
            require(id.matches(Regex("[a-f0-9]{32}")) && seen.add(id))
            val severity = item.getString("severity")
            require(severity in setOf("error","warn","unknown"))
            if (severity != "unknown") {
                val state = item.getString("state")
                require(state.matches(Regex("[a-z-]{1,48}")))
                current.add(id + ":" + state)
            }
        }
        // Unknown coverage cannot prove that a previous alert was resolved.
        val coverage = center.getJSONObject("monitor").optJSONObject("coverage")
        if (coverage == null || coverage.getInt("unknown_targets") != 0 ||
            (0 until rows.length()).any { rows.getJSONObject(it).getString("severity") == "unknown" }) return null
        val old = alerts
        alerts = current
        return if (old == null) 0 else (current - old).size
    }

    fun codex(receipt: JSONObject, node: String, requestId: String): Int {
        IccEventCenter.codex(receipt,node,requestId,null)
        val rows = receipt.getJSONObject("result").getJSONArray("events")
        val highest = if (rows.length() == 0) 0L else rows.getJSONObject(0).getLong("seq")
        if (codexNode != node || sequence == null) {
            codexNode = node; sequence = highest
            return 0
        }
        val old = sequence!!
        // Empty pages, retention, or a reset DB do not reset a watermark.
        if (highest <= old) return 0
        var count = 0
        for (i in 0 until rows.length()) {
            val row = rows.getJSONObject(i)
            if (row.getLong("seq") > old && row.getString("kind") in
                setOf("approval","turn/completed","disconnected","event-omitted")) count++
        }
        sequence = highest
        return count
    }
}
