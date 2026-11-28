package net.oxog.phonebox.deskpanel

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RemoteAddressTest {
    @Test
    fun acceptsCanonicalIPv4AndDnsWithoutChangingLegacyRules() {
        assertEquals("152.70.28.205", AgentLink.PairLink.remoteAddress("152.70.28.205"))
        assertEquals("phone.example.org", AgentLink.PairLink.remoteAddress("Phone.Example.org"))
        assertTrue(AgentLink.PairLink.isLocalAddress("192.168.1.10"))
        assertFalse(AgentLink.PairLink.isLocalAddress("152.70.28.205"))
    }

    @Test
    fun rejectsNonCanonicalOrInjectedAuthorities() {
        listOf("127.1", "152.070.28.205", "https://phone.example.org", "alice@phone.example.org",
            "phone.example.org:8443", "phone.example.org/path", "phone.example.org#fragment",
            "phone.example.org,", "-phone.example.org", "phone.example.org ", "phone..example.org")
            .forEach { assertNull(it, AgentLink.PairLink.remoteAddress(it)) }
    }
}
