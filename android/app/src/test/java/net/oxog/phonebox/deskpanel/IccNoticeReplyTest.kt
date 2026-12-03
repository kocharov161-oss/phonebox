package net.oxog.phonebox.deskpanel

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class IccNoticeReplyTest {
    private fun body(cursor: Long, count: Int) = JSONObject().put("schema",1)
        .put("cursor",cursor).put("count",count).put("complete",false)

    @Test fun initialSnapshotCannotReplayHistory() {
        assertEquals(IccNoticeReply.Value(12,0),IccNoticeReply.parse(body(12,0).toString(),null))
        assertTrue(runCatching { IccNoticeReply.parse(body(12,1).toString(),null) }.isFailure)
    }

    @Test fun nextCursorAndNoDuplicateCount() {
        assertEquals(IccNoticeReply.Value(15,2),IccNoticeReply.parse(body(15,2).toString(),12))
        assertEquals(IccNoticeReply.Value(15,0),IccNoticeReply.parse(body(15,0).toString(),15))
        assertTrue(runCatching { IccNoticeReply.parse(body(15,1).toString(),15) }.isFailure)
        assertTrue(runCatching { IccNoticeReply.parse(body(14,0).toString(),15) }.isFailure)
    }

    @Test fun strictSchemaAndBoundedValues() {
        val invalid = listOf(body(-1,0),body(9007199254740992L,0),body(12,20001),
            body(12,-1),body(12,0).put("cursor","12"),body(12,0).put("count",true),
            body(12,0).put("complete",true),body(12,0).put("secret","no"),
            body(12,0).put("schema",2))
        for (bad in invalid)
            assertTrue(runCatching { IccNoticeReply.parse(bad.toString(),null) }.isFailure)
    }
}
