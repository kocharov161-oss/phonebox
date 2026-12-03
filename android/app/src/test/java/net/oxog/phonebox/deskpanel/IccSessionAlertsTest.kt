package net.oxog.phonebox.deskpanel

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class IccSessionAlertsTest {
    private val tracker = IccSessionAlerts()
    private val alertId = "a".repeat(32)
    private fun alert(state: String = "inactive") = JSONObject()
        .put("id",alertId).put("target","icebook").put("check","service:xray.service")
        .put("state",state).put("severity","error")
    private fun infra(vararg alerts: JSONObject, fresh: Boolean = true, total: Int = alerts.size,
                      unknown: Int = 0): JSONObject = JSONObject().put("event_center",
        JSONObject().put("schema",1).put("alerts",JSONArray(alerts.toList())).put("alerts_total",total)
            .put("monitor",JSONObject().put("state",if (fresh) "fresh" else "stale")
                .put("coverage",JSONObject().put("unknown_targets",unknown))))
    private fun event(seq: Long, kind: String = "turn/completed", node: String = "icebook") =
        JSONObject().put("source","codex").put("target",node).put("time_basis","observed")
            .put("seq",seq).put("at",100L + seq).put("kind",kind).put("state","completed")
    private fun receipt(vararg events: JSONObject, node: String = "icebook", request: String = "read") =
        JSONObject().put("id",request).put("node",node).put("method","activity").put("state","succeeded")
            .put("result_available",true).put("result",JSONObject().put("schema",1)
                .put("target",node).put("events",JSONArray(events.toList())).put("receipts",JSONArray())
                .put("next_before",JSONObject.NULL))

    @Test fun initialSnapshotDoesNotReplayOldAlerts() {
        assertEquals(0,tracker.infrastructure(infra(alert())))
        assertEquals(0,tracker.infrastructure(infra(alert())))
        assertEquals(0,tracker.infrastructure(infra()))
        assertEquals(1,tracker.infrastructure(infra(alert())))
        assertEquals(0,tracker.infrastructure(infra(alert())))
    }

    @Test fun uncertainObservationCannotClearExistingAlert() {
        assertEquals(0,tracker.infrastructure(infra(alert())))
        assertNull(tracker.infrastructure(infra(fresh=false)))
        assertNull(tracker.infrastructure(infra(total=2)))
        assertNull(tracker.infrastructure(infra(unknown=1)))
        assertEquals(0,tracker.infrastructure(infra(alert())))
        assertEquals(1,tracker.infrastructure(infra(alert("unreachable"))))
    }

    @Test fun malformedAlertDoesNotReplaceBaseline() {
        tracker.infrastructure(infra(alert()))
        assertTrue(runCatching { tracker.infrastructure(infra(alert(),alert())) }.isFailure)
        assertEquals(0,tracker.infrastructure(infra(alert())))
    }

    @Test fun codexWatermarkOnlyCountsNewRelevantEvents() {
        assertEquals(0,tracker.codex(receipt(event(2)), "icebook","read"))
        assertEquals(2,tracker.codex(receipt(event(5,"approval"),event(4,"turn/started"),event(3),event(2)),"icebook","read"))
        assertEquals(0,tracker.codex(receipt(event(5),event(4),event(3)),"icebook","read"))
        assertEquals(0,tracker.codex(receipt(),"icebook","read"))
        assertEquals(0,tracker.codex(receipt(event(4)),"icebook","read"))
        assertEquals(1,tracker.codex(receipt(event(6)),"icebook","read"))
    }

    @Test fun codexRejectsWrongRequestAndTargetBeforeAdvancing() {
        tracker.codex(receipt(event(1)),"icebook","read")
        assertTrue(runCatching { tracker.codex(receipt(event(8),request="other"),"icebook","read") }.isFailure)
        assertTrue(runCatching { tracker.codex(receipt(event(8,node="other")),"icebook","read") }.isFailure)
        assertEquals(1,tracker.codex(receipt(event(2)),"icebook","read"))
    }

    @Test fun nodeAndNewSessionGetIndependentBaselines() {
        tracker.codex(receipt(event(1)),"icebook","read")
        assertEquals(0,tracker.codex(receipt(event(100,node="other"),node="other"),"other","read"))
        assertEquals(1,tracker.codex(receipt(event(101,node="other"),node="other"),"other","read"))
        tracker.reset()
        assertEquals(0,tracker.codex(receipt(event(102,node="other"),node="other"),"other","read"))
        assertEquals(0,tracker.infrastructure(infra(alert())))
    }
}
