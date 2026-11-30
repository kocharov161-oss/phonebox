package net.oxog.phonebox.deskpanel

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class CodexCheckpointTest {
    private val checkpoint = CodexCheckpoint("icebook","a".repeat(32),"project","thread","turn",true,false,
        CodexReceipt("request-1","send"))

    @Test fun roundTripPendingWithoutSensitiveFields() {
        val json = checkpoint.json()
        assertEquals(checkpoint,CodexCheckpoint.parse(JSONObject(json.toString())))
        assertEquals(setOf("id","method"),json.getJSONObject("pending").keys().asSequence().toSet())
        assertFalse(json.has("text"))
        assertFalse(json.has("token"))
    }
    @Test fun malformedOrUnknownFieldFailsClosed() {
        for (invalid in listOf(
            checkpoint.json().put("prompt","secret"),
            checkpoint.json().put("epoch","wrong"),
            checkpoint.json().put("active","true"),
            checkpoint.json().put("pending",JSONObject().put("id","request-2").put("method","events")),
            checkpoint.json().put("turn",JSONObject.NULL))) {
            assertTrue(runCatching { CodexCheckpoint.parse(invalid) }.isFailure)
        }
    }
    @Test fun idleAndUncertainStateRemainDistinct() {
        val idle = checkpoint.copy(active=false,uncertain=false,pending=null)
        val uncertain = idle.copy(uncertain=true)
        assertEquals(idle,CodexCheckpoint.parse(idle.json()))
        assertEquals(uncertain,CodexCheckpoint.parse(uncertain.json()))
    }
}
