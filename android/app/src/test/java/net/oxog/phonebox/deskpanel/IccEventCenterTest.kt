package net.oxog.phonebox.deskpanel

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class IccEventCenterTest {
    private val node = "icebook"
    private val request = "archive-read"
    private fun event(seq: Long = 2L, at: Long = 120L) = JSONObject()
        .put("source","codex").put("target",node).put("time_basis","observed")
        .put("seq",seq).put("kind","turn/completed").put("state","completed").put("at",at)
        .put("text","PRIVATE PROMPT")
    private fun receipt(events: JSONArray = JSONArray().put(event()), next: Any = JSONObject.NULL): JSONObject {
        val archive = JSONObject().put("schema",1).put("target",node).put("events",events)
            .put("next_before",next).put("receipts",JSONArray().put(JSONObject()
                .put("source","codex").put("target",node).put("kind","request-receipt")
                .put("time_basis","finished").put("at",100).put("check","send").put("state","succeeded")
                .put("result","PRIVATE OUTPUT")))
            .put("worker",JSONObject().put("state","online"))
            .put("background",JSONObject().put("fresh",false)
                .put("value",JSONObject().put("connected",true).put("gap",true)))
        return JSONObject().put("id",request).put("node",node).put("method","activity")
            .put("state","succeeded").put("result_available",true).put("result",archive)
    }
    private fun infra(fresh: Boolean = true): JSONObject {
        val center = JSONObject().put("schema",1)
            .put("monitor",JSONObject().put("state",if (fresh) "fresh" else "stale"))
            .put("alerts_total",1).put("alerts",JSONArray().put(JSONObject()
                .put("target",node).put("check","service:xray.service").put("state","inactive")))
        val audit = JSONObject().put("schema",1)
            .put("operation",JSONObject().put("next_before",JSONObject.NULL))
            .put("monitor",JSONObject().put("state","available").put("next_before",JSONObject.NULL))
            .put("items",JSONArray().put(JSONObject().put("source","operation").put("target",node)
                .put("check","restart").put("kind","approved").put("state","running").put("at",110)
                .put("result","PRIVATE SECRET")))
        return JSONObject().put("event_center",center).put("audit",audit)
    }

    @Test fun combinedTimelineAndSeparateReceipt() {
        val page = IccEventCenter.codex(receipt(),node,request,null)
        val infrastructure = IccEventCenter.infrastructure(infra())
        val text = IccEventCenter.render(listOf(infrastructure,page))
        assertTrue(text.contains("service:xray.service"))
        assertTrue(text.contains("служба остановлена"))
        assertTrue(text.contains("данные устарели"))
        assertTrue(text.contains("возможны пропуски"))
        assertTrue(text.contains("Лимиты: нет актуального наблюдения"))
        assertTrue(text.indexOf("завершение задачи") < text.indexOf("допуск владельца"))
        assertTrue(text.indexOf("допуск владельца") < text.indexOf("квитанция запроса send"))
        assertFalse(text.contains("PRIVATE"))
    }

    @Test fun staleMonitorNeverReportsCurrentAlerts() {
        val source = IccEventCenter.infrastructure(infra(false))
        val text = IccEventCenter.render(listOf(source))
        assertTrue(text.contains("состояние неизвестно"))
        assertFalse(text.contains("service:xray.service"))
        assertTrue(text.contains("допуск владельца"))
    }

    @Test fun paginationDoesNotRepeatReceipts() {
        val page = IccEventCenter.codex(receipt(JSONArray().put(event(2)),2L),node,request,3L)
        assertEquals(2L,page.next)
        assertEquals(1,page.entries.size)
        assertFalse(IccEventCenter.render(listOf(page)).contains("квитанция"))
    }

    @Test fun wrongIdentityAndInvalidCursorRejected() {
        val bad = listOf(
            receipt().put("id","other"),
            receipt().put("node","other"),
            receipt(JSONArray().put(event().put("target","other"))),
            receipt(JSONArray().put(event().put("seq",1.5))),
            receipt(JSONArray().put(event(2)).put(event(2))),
            receipt(next=3L),
            receipt(JSONArray().put(event().put("at","120"))))
        for (r in bad) {
            assertTrue(runCatching { IccEventCenter.codex(r,node,request,null) }.isFailure)
        }
    }

    @Test fun absentAuditIsNotReportedAsEmptyHealthyHistory() {
        val r = infra()
        r.remove("audit")
        val source = IccEventCenter.infrastructure(r)
        assertTrue(source.notes.any { it.contains("Долговременный аудит: API не поддерживается") })
        assertTrue(source.entries.isEmpty())
    }

    @Test fun invalidLimitsNotDisplayedAsKnown() {
        val r = receipt()
        r.getJSONObject("result").put("limits",JSONObject().put("fresh",true)
            .put("value",JSONObject().put("primary",JSONObject().put("usedPercent","42"))))
        val text = IccEventCenter.render(listOf(IccEventCenter.codex(r,node,request,null)))
        assertTrue(text.contains("нет актуального наблюдения"))
        assertFalse(text.contains("42%"))
    }
}
