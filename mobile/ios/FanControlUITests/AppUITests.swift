import XCTest

/// The whole app against the demo server of mobile/fixtures.py on this Mac.
final class AppUITests: XCTestCase {
    private let app = XCUIApplication()

    private func shot(_ name: String) {
        let a = XCTAttachment(screenshot: app.screenshot())
        a.name = name
        a.lifetime = .keepAlways
        add(a)
    }

    private func see(_ e: XCUIElement, _ seconds: Double = 25, line: UInt = #line) { XCTAssertTrue(e.waitForExistence(timeout: seconds), "\(e)", line: line) }

    /// Scrolls until the element can be touched, then touches it.
    private func tap(_ e: XCUIElement, line: UInt = #line) {
        see(e, line: line)
        reach(e)
        e.tap()
    }

    private func reach(_ e: XCUIElement) {
        let floor = app.frame.height * 0.82
        for _ in 0..<25 where !e.isHittable || e.frame.maxY > floor || e.frame.minY < 110 {
            let up = e.frame.midY > app.frame.midY
            let from = app.coordinate(withNormalizedOffset: CGVector(dx: 0.02, dy: up ? 0.6 : 0.4))
            from.press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.02, dy: up ? 0.35 : 0.65)), withVelocity: .slow, thenHoldForDuration: 0.1)
        }
    }

    func testEverything() {
        continueAfterFailure = false
        app.launch()
        let address = app.textFields["address"], password = app.secureTextFields["password"]
        see(address)
        address.tap()
        address.typeText("127.0.0.1:18443")
        password.tap()
        password.typeText("wrong-password\n")
        if !app.alerts["Is this your Fan Control?"].waitForExistence(timeout: 25) { XCTFail(app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator: " | ")) }
        shot("1-trust")
        app.alerts.buttons["Trust and sign in"].tap()
        see(app.staticTexts["Wrong password"])
        password.tap()
        password.typeText("fan-control-demo\n")  // a secure field that is entered again starts empty
        let rack = app.buttons["server-Rack 1U"]
        see(rack)
        shot("2-overview")
        let no = app.buttons["Not Now"]  // the phone offers to keep the password
        if no.waitForExistence(timeout: 10) {
            for _ in 0..<5 where no.exists {  // a tap while it still slides in is lost
                sleep(2)
                if no.exists { no.tap() }
            }
        }
        XCTAssertTrue(no.waitForNonExistence(timeout: 10))

        rack.tap()
        see(app.staticTexts["Right now"])
        sleep(2)
        shot("3-server")
        tap(app.buttons["Hold a temperature"])
        tap(app.buttons["1 h"])
        tap(app.buttons["Apply"])
        let cancel = app.buttons["cancel-target"]
        see(cancel)
        shot("4-hold")
        tap(cancel)
        XCTAssertTrue(cancel.waitForNonExistence(timeout: 20))

        // drag the second point of the curve up, save, and see that the server kept it
        let point = app.descendants(matching: .any)["point-2"].firstMatch
        see(point)
        reach(point)
        XCTAssertEqual(point.value as? String, "50 degrees, 30 percent")
        let at = point.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        at.press(forDuration: 0.1, thenDragTo: at.withOffset(CGVector(dx: 0, dy: -16)), withVelocity: .slow, thenHoldForDuration: 0.2)
        let moved = point.value as? String
        XCTAssertTrue(["50 degrees, 37 percent", "50 degrees, 38 percent", "50 degrees, 39 percent", "50 degrees, 40 percent"].contains(moved), moved ?? "nothing")
        shot("5-curve")
        tap(app.buttons["Save"])
        XCTAssertTrue(app.buttons["Discard"].waitForNonExistence(timeout: 20))
        XCTAssertEqual(point.value as? String, moved)
        reach(app.staticTexts["Mode"])
        shot("6-rest")

        app.navigationBars.buttons.firstMatch.tap()
        tap(app.buttons["server-Tower"])
        see(app.staticTexts["History"])
        shot("7-tower")
        app.navigationBars.buttons.firstMatch.tap()
        tap(app.buttons["Account"])
        tap(app.buttons["Sign out"])
        see(address)
    }
}
