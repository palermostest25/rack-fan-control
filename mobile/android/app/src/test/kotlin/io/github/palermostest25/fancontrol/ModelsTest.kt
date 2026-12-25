package io.github.palermostest25.fancontrol

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** The answers in mobile/fixtures come from the demo server (mobile/fixtures.py), so both apps are held to the real API. */
class ModelsTest {
    private fun fixture(name: String) = JSONObject(File("../../fixtures/$name.json").readText())

    @Test fun overview() {
        val o = Overview.parse(fixture("overview"))
        assertTrue(o.admin)
        val s = o.servers.single { it.floors }
        assertEquals("Rack 1U", s.name)
        assertTrue(s.cpu!! > 0)
        assertTrue(s.spark.isNotEmpty())
        assertEquals("Offline", s.copy(stale = true).status.text)
        assertEquals(Tone.BAD, s.copy(error = "x").status.tone)
        assertTrue(o.servers.any { !it.floors })
    }

    @Test fun floor() {
        val f = Floor.parse(fixture("floor"))
        assertEquals("monitor", f.mode)
        assertEquals(7, f.fans.size)
        assertEquals("Balanced", f.profileName)
        assertEquals(82.0, f.targetTop, 0.0)
        assertEquals("More cooling, +10 points", f.runtime.single { it.key == "boost" }.text)
        assertTrue(f.runtime.single().left!! in 1.0..3600.0)
        assertTrue(f.openChecks.isNotEmpty())
        assertEquals("why", f.copy(phase = "emergency", phaseWhy = "why").alert)
    }

    @Test fun curves() {
        val f = Floor.parse(fixture("floor"))
        val p = f.profiles.single { it.id == "balanced" }
        val c = p.curves.first()
        assertEquals(35.0, c.at(55.0), 0.01)
        assertEquals(CurvePoint(59.0, 30.0), c.moved(1, 90.0, 5.0).points[1].copy(percent = 30.0))  // not past the next point,
        assertEquals(25.0, c.moved(1, 50.0, 5.0).points[1].percent, 0.0)                          // nor under the one before
        assertEquals(6, c.added(55.2).points.size)
        assertEquals(c, c.added(50.0))
        assertEquals(4, c.removed(0).points.size)
        val sent = f.with(p.copy(most = 60.0).with(0, c.moved(1, 52.0, 33.0)))
        assertEquals(f.profiles.size, sent.length())
        val b = sent.getJSONObject("balanced")
        assertEquals(60.0, b.getDouble("max_floor"), 0.0)
        assertEquals(33.0, b.getJSONArray("curves").getJSONObject(0).getJSONArray("points").getJSONArray(1).getDouble(1), 0.0)
        assertEquals("cpu", b.getJSONArray("curves").getJSONObject(0).getString("id"))
        assertTrue(f.now("cpu")!! > 0)
    }

    @Test fun historyAndPreview() {
        assertTrue(Point.parse(fixture("history")).any { it.cpu != null && it.fan != null })
        assertTrue(Preview.parse(fixture("preview")).text.isNotEmpty())
    }

    @Test fun missingIsNotZero() {
        val s = Server.parse(JSONObject("""{"id":"a","cpu_temp":null}"""))
        assertNull(s.cpu)
        assertEquals("—", deg(s.cpu))
    }

    @Test fun addresses() {
        assertEquals("https://192.0.2.7:8444", baseUrl(" 192.0.2.7:8444 "))
        assertEquals("https://fans.lan", baseUrl("https://fans.lan/#/server/x"))
        assertEquals("http://nas:8080", baseUrl("http://nas:8080/"))
        assertEquals("https://[fd00::1]:8444", baseUrl("https://[fd00::1]:8444"))
        listOf("", "ftp://x", "https://", "https://me@x", "a b").forEach { assertNull(it, baseUrl(it)) }
    }

    @Test fun versions() {
        assertTrue(newer("v3.10.0", "3.9.1"))
        assertFalse(newer("v3.1.0", "3.1.0"))
        assertFalse(newer("nightly", "3.1.0"))
    }

    @Test fun requests() {
        assertTrue(Ask.Full(null).json().isNull("minutes"))
        assertEquals("override", Ask.UseProfile("night", 60).json().getString("key"))
        assertEquals("1 h 5 min", left(3900.0))
    }
}
