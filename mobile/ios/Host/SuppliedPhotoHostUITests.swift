import XCTest

/// Run only on a disposable simulator seeded with a validated empty scan and
/// generated JPEGs. No network, account, real-photo or physical-device fixture.
final class SuppliedPhotoHostUITests: XCTestCase {
    @MainActor
    func testSuppliedPhotoSelectionReviewRetakeCancelAndFiveViewRestart() throws {
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(app.buttons["Select photo"].waitForExistence(timeout: 15))
        XCTAssertTrue(app.staticTexts["Lay the book flat and hold the phone level. Fit the whole front cover inside the rectangle."].exists)
        attach(app, "served-guide")
        app.buttons["Select photo"].tap()
        XCTAssertTrue(app.navigationBars["Photos"].waitForExistence(timeout: 10))
        attach(app, "system-picker")
        app.buttons["Cancel"].tap()
        XCTAssertTrue(app.buttons["Select photo"].waitForExistence(timeout: 10))

        // The isolated simulator fixture puts six newly generated JPEGs first;
        // built-in Simulator sample assets below them must not be selected.
        chooseGeneratedPhoto(app, index: 0)
        show(app.buttons["Retake"], in: app)
        attach(app, "review-before-retake")
        app.buttons["Retake"].tap()
        XCTAssertTrue(app.buttons["Select photo"].waitForExistence(timeout: 10))

        let ready = app.staticTexts["Required photos accepted. Upload integration is not available in this preview."]
        for index in 1...5 {
            chooseGeneratedPhoto(app, index: index)
            // Restart once while still reviewing, and after every acceptance.
            if index == 1 {
                app.terminate(); app.launch()
                XCTAssertTrue(app.buttons["Accept"].waitForExistence(timeout: 15))
                attach(app, "review-restored-after-restart")
            }
            show(app.buttons["Accept"], in: app)
            app.buttons["Accept"].tap()
            if index < 5 {
                XCTAssertTrue(app.buttons["Select photo"].waitForExistence(timeout: 10))
                XCTAssertFalse(ready.exists)
            } else {
                XCTAssertTrue(ready.waitForExistence(timeout: 10))
                XCTAssertFalse(app.buttons["Select photo"].exists)
                attach(app, "five-required-views-accepted")
            }
            app.terminate(); app.launch()
        }
        XCTAssertTrue(ready.waitForExistence(timeout: 15))
        XCTAssertTrue(app.staticTexts["Accepted"].exists)
        show(app.buttons["Retake"], in: app)
        app.buttons["Retake"].tap()
        XCTAssertTrue(app.buttons["Cancel"].waitForExistence(timeout: 10))
        app.buttons["Cancel"].tap()
        XCTAssertTrue(app.staticTexts["Accepted"].waitForExistence(timeout: 10))
        XCTAssertTrue(ready.exists)
        attach(app, "accepted-replacement-cancel-preserved")
    }

    @MainActor
    private func chooseGeneratedPhoto(_ app: XCUIApplication, index: Int) {
        show(app.buttons["Select photo"], in: app)
        app.buttons["Select photo"].tap()
        let photo = app.images.matching(identifier: "PXGGridLayout-Info").element(boundBy: index)
        XCTAssertTrue(photo.waitForExistence(timeout: 10))
        // Photos exposes grid images with a real frame but no AX hit point on
        // this runtime. Tap the center of that freshly resolved element frame.
        photo.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        XCTAssertTrue(app.buttons["Accept"].waitForExistence(timeout: 15))
        XCTAssertFalse(app.buttons["Select photo"].exists)
    }

    @MainActor
    private func show(_ element: XCUIElement, in app: XCUIApplication) {
        XCTAssertTrue(element.waitForExistence(timeout: 10))
        for _ in 0..<3 where !element.isHittable { app.scrollViews.firstMatch.swipeUp() }
        XCTAssertTrue(element.isHittable)
    }

    @MainActor
    private func attach(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
