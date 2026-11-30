package net.oxog.phonebox.deskpanel

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class CodexCardTest {
    private fun card() = JSONObject()
        .put("approval","a1").put("thread","t1").put("turn","u1").put("item","i1")
        .put("action","item/commandExecution/requestApproval")
        .put("command","printf \"Привет 🌐\"\n\\path").put("cwd","/home/test/проект")
        .put("reason",JSONObject.NULL).put("can_accept",true)

    @Test fun matchesPythonVector() {
        assertEquals("04d91d7f7619e3796267fb53788990dfa596b8562db28ceb9d55c09879718c6c",CodexCard.hash(card()))
    }
    @Test fun changedScopeChangesHash() {
        assertNotEquals(CodexCard.hash(card()),CodexCard.hash(card().put("cwd","/tmp")))
    }
    @Test fun failsClosedForOpaqueCommands() {
        assertTrue(CodexCard.acceptable(card()))
        assertFalse(CodexCard.acceptable(card().put("can_accept",false)))
        assertFalse(CodexCard.acceptable(card().put("action","item/fileChange/requestApproval")))
        assertFalse(CodexCard.acceptable(card().put("command","echo \u202eabc")))
        assertFalse(CodexCard.acceptable(card().put("cwd",JSONObject.NULL)))
    }
}
