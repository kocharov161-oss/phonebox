package net.oxog.phonebox.deskpanel

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class IccBackgroundSnapshotTest {
    private fun node(state: String = "ok", up: Any = 1, active: Boolean = true, backup: Any = 1) =
        JSONObject().put("id","icebook").put("state",state).put("active",active)
            .put("services",JSONArray().put(JSONObject().put("name","xray.service").put("up",up))
                .put(JSONObject().put("name","Контейнер Docker · abc").put("up",1)))
            .put("backup",JSONObject().put("readable",backup))

    private fun site(state: String = "ok") = JSONObject().put("id","site").put("state",state)
    private fun reply(n: JSONObject = node(), s: JSONObject = site()) = JSONObject().put("dashboard",
        JSONObject().put("nodes",JSONArray().put(n)).put("sites",JSONArray().put(s)))

    private fun read(n: JSONObject = node(), s: JSONObject = site()) =
        IccBackgroundSnapshot.read(reply(n,s))

    @Test fun baselineAndRepeat() {
        val first = IccBackgroundSnapshot.advance(emptyMap(),read(node(up=0)))
        assertEquals(0,first.newFaults)
        assertEquals(0,IccBackgroundSnapshot.advance(first.states,read(node(up=0))).newFaults)
        val recovered = IccBackgroundSnapshot.advance(first.states,read())
        assertEquals(0,recovered.newFaults)
        assertEquals(1,IccBackgroundSnapshot.advance(recovered.states,read(node(up=0))).newFaults)
    }

    @Test fun unavailableNodeDoesNotInventServiceOrBackupFault() {
        val first = IccBackgroundSnapshot.advance(emptyMap(),read())
        val down = IccBackgroundSnapshot.advance(first.states,read(node("unreachable",up=0,backup=0)))
        assertEquals(1,down.newFaults)
        assertEquals("ok",down.states["node:icebook:service:xray.service"])
        assertEquals("ok",down.states["node:icebook:backup"])
        val up = IccBackgroundSnapshot.advance(down.states,read(node(up=0,backup=0)))
        assertEquals(2,up.newFaults)
    }

    @Test fun unknownDoesNotClearPreviousFault() {
        val first = IccBackgroundSnapshot.advance(emptyMap(),read(node(up=0),site("http-error")))
        val stale = IccBackgroundSnapshot.advance(first.states,read(node("stale",up=1),site("pending")))
        assertEquals(0,stale.newFaults)
        assertEquals("inactive",stale.states["node:icebook:service:xray.service"])
        assertEquals("http-error",stale.states["site:site:availability"])
        assertEquals(0,IccBackgroundSnapshot.advance(stale.states,read(node(up=0),site("http-error"))).newFaults)
    }

    @Test fun inactiveAndNonNumericValuesAreNotFaults() {
        val first = IccBackgroundSnapshot.advance(emptyMap(),read())
        val invalid = IccBackgroundSnapshot.advance(first.states,read(node(up="0",backup=true),site("pending")))
        assertEquals(0,invalid.newFaults)
        val disabled = read(node("unreachable",active=false))
        assertFalse(disabled.keys.any { it.startsWith("node:") })
        assertFalse(read().keys.any { it.contains("Docker") })
    }

    @Test fun persistedStateAndIdentityChecks() {
        val first = IccBackgroundSnapshot.advance(emptyMap(),read())
        val restored = IccBackgroundSnapshot.restore(JSONObject(first.states).toString())
        assertEquals(first.states,restored)
        assertEquals(1,IccBackgroundSnapshot.advance(restored,read(s=site("timeout"))).newFaults)
        assertTrue(runCatching { IccBackgroundSnapshot.read(JSONObject()) }.isFailure)
        assertTrue(runCatching { read(s=site().put("id","icebook")) }.isFailure)
        assertTrue(runCatching { IccBackgroundSnapshot.restore("{\"a\":\"arbitrary\"}") }.isFailure)
    }

    @Test fun absentChecksDoNotClaimRecovery() {
        val first = IccBackgroundSnapshot.advance(emptyMap(),read(node(up=0)))
        val removed = IccBackgroundSnapshot.advance(first.states,read(node(active=false)))
        assertEquals(0,removed.newFaults)
        assertEquals(0,IccBackgroundSnapshot.advance(removed.states,read(node(up=0))).newFaults)
    }
}
