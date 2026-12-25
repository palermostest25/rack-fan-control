@testable import FanControl
import XCTest

/// The answers in mobile/fixtures come from the demo server (mobile/fixtures.py), so both apps are held to the real API.
final class ModelsTests: XCTestCase {
    private func fixture(_ name: String) throws -> JSON {
        let url = URL(filePath: #filePath).deletingLastPathComponent().appending(path: "../../fixtures/\(name).json").standardized
        return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? JSON)
    }

    func testOverview() throws {
        let o = try Overview(fixture("overview"))
        XCTAssertTrue(o.admin)
        let s = try XCTUnwrap(o.servers.first { $0.floors })
        XCTAssertEqual(s.name, "Rack 1U")
        XCTAssertGreaterThan(try XCTUnwrap(s.cpu), 0)
        XCTAssertFalse(s.spark.isEmpty)
        XCTAssertTrue(o.servers.contains { !$0.floors })
        XCTAssertEqual(try Server(["id": "a", "stale": true]).status.text, "Offline")
    }

    func testFloor() throws {
        var f = try Floor(fixture("floor"))
        XCTAssertEqual(f.mode, "monitor")
        XCTAssertEqual(f.fans.count, 7)
        XCTAssertEqual(f.profiles.first?.name, "Balanced")
        XCTAssertEqual(f.targetTop, 82)
        XCTAssertEqual(f.runtime.map(\.text), ["More cooling, +10 points"])
        XCTAssertFalse(f.openChecks.isEmpty)
        f.phase = "emergency"; f.phaseWhy = "why"
        XCTAssertEqual(f.alert, "why")
    }

    func testCurves() throws {
        let f = try Floor(fixture("floor"))
        var p = try XCTUnwrap(f.profiles.first { $0.id == "balanced" })
        let c = p.curves[0]
        XCTAssertEqual(c.at(55), 35, accuracy: 0.01)
        XCTAssertEqual(c.moved(1, 90, 5).points[1], CurvePoint(celsius: 59, percent: 25))  // between its neighbours
        XCTAssertEqual(c.added(55.2).points.count, 6)
        XCTAssertEqual(c.added(50).points.count, 5)
        XCTAssertEqual(c.removed(0).points.count, 4)
        p.most = 60
        p.curves[0] = c.moved(1, 52, 33)
        let sent = f.with(p), b = try XCTUnwrap(sent["balanced"] as? JSON)
        XCTAssertEqual(sent.count, f.profiles.count)
        XCTAssertEqual(b.num("max_floor"), 60)
        XCTAssertEqual((b.list("curves")[0]["points"] as? [[Double]])?[1], [52, 33])
        XCTAssertEqual(b.list("curves")[0].str("id"), "cpu")
        XCTAssertTrue(JSONSerialization.isValidJSONObject(sent))
        XCTAssertNotNil(f.now("cpu"))
    }

    func testHistoryAndPreview() throws {
        XCTAssertTrue(try Point.parse(fixture("history")).contains { $0.cpu != nil && $0.fan != nil })
        XCTAssertFalse(try Preview(fixture("preview")).text.isEmpty)
    }

    func testMissingIsNotZero() throws {
        XCTAssertNil(try Server(["id": "a", "cpu_temp": NSNull()]).cpu)
        XCTAssertEqual(deg(nil), "—")
    }

    func testAddresses() {
        XCTAssertEqual(baseURL(" 192.0.2.7:8444 ")?.absoluteString, "https://192.0.2.7:8444")
        XCTAssertEqual(baseURL("https://fans.lan/#/server/x")?.absoluteString, "https://fans.lan")
        XCTAssertEqual(baseURL("http://nas:8080/")?.absoluteString, "http://nas:8080")
        for bad in ["", "ftp://x", "https://", "https://me@x", "a b"] { XCTAssertNil(baseURL(bad), bad) }
    }

    func testVersionsAndTimes() {
        XCTAssertTrue(newer("v3.10.0", "3.9.1"))
        XCTAssertFalse(newer("v3.1.0", "3.1.0"))
        XCTAssertFalse(newer("nightly", "3.1.0"))
        XCTAssertEqual(left(3900), "1 h 5 min")
        XCTAssertTrue(Ask.full.json(minutes: nil)["minutes"] is NSNull)
    }
}
