import XCTest

final class CompanionUITests: XCTestCase {
  func testPickupPreviewPreservesPendingAgreement() throws {
    let app = XCUIApplication()
    app.launch()
    app.tabBars.buttons["Now"].tap()
    app.buttons["Plan a trip"].tap()
    let start = app.buttons["I’ve arrived"]
    try XCTSkipUnless(start.exists, "Use a simulator without a personal visit in progress.")
    start.tap()

    func enter(_ label: String, _ value: String) {
      let item = app.descendants(matching: .any)
        .matching(NSPredicate(format: "placeholderValue == %@", label)).firstMatch
      item.tap()
      item.typeText(value)
      if app.keyboards.buttons["return"].exists { app.keyboards.buttons["return"].tap() }
    }
    func select(_ label: String) {
      let button = app.buttons[label].firstMatch
      for _ in 0..<5 {
        if button.exists && button.isHittable && button.frame.midY < app.frame.maxY - 65 { break }
        app.swipeUp()
      }
      button.tap()
    }

    enter("Venue or building", "Fictional concert hall")
    select("Start this visit")
    select("Something changed")
    enter("What changed?", "The lobby has closed.")
    enter("New pickup point", "East desk")
    select("Save proposed pickup")
    select("Review pickup message")
    XCTAssertTrue(app.navigationBars["Pickup message"].waitForExistence(timeout: 4))
    XCTAssertTrue(
      app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "East desk")).firstMatch
        .exists)
    let includeLink = app.buttons["Include a private reply link"]
    if includeLink.exists {
      includeLink.tap()
      XCTAssertTrue(app.buttons["Share pickup proposal"].waitForExistence(timeout: 8))
      XCTAssertTrue(app.navigationBars["Pickup message"].exists)
    }
    app.buttons["Done"].tap()
    XCTAssertTrue(app.staticTexts["Awaiting confirmation"].exists)
    select("I confirmed with them")
    app.buttons["Confirm pickup point"].tap()
    XCTAssertTrue(app.staticTexts["Confirmed by you"].waitForExistence(timeout: 4))
    app.tabBars.buttons["Guard"].tap()
    select("Remind me when I stop")
    select("I’ve stopped")
    XCTAssertTrue(app.navigationBars["Arriving here"].waitForExistence(timeout: 5))
    select("Finish this visit")
    app.buttons["Finish and clear"].tap()
  }

  func testSchoolHelpWorksWithoutPairingOrSpeaking() throws {
    let app = XCUIApplication()
    app.launch()
    app.tabBars.buttons["Get Help"].tap()
    app.buttons["School emergency help"].tap()
    XCTAssertTrue(
      app.staticTexts["If you hear shots at school"].firstMatch.waitForExistence(timeout: 5)
        || app.links.containing(NSPredicate(format: "label CONTAINS 'Call 911'")).firstMatch.exists)
    let quiet = app.switches["Pause my routine Jarvis cues"]
    XCTAssertTrue(quiet.exists)
    let control = quiet.coordinate(withNormalizedOffset: CGVector(dx: 0.92, dy: 0.5))
    if quiet.value as? String != "1" { control.tap() }
    XCTAssertEqual(quiet.value as? String, "1")
    capture(app, "SchoolHelp")
    app.tabBars.buttons["Guard"].tap()
    app.buttons["Rescue call"].tap()
    app.buttons["Ring now"].tap()
    XCTAssertTrue(
      app.staticTexts["Rescue cues are paused during school quiet mode."].waitForExistence(
        timeout: 5))
    app.tabBars.buttons["Get Help"].tap()
    if !quiet.exists { app.buttons["School emergency help"].tap() }
    control.tap()
  }

  func testSchoolQuietPausesAndRestoresAnExistingLocalTimer() throws {
    let app = XCUIApplication()
    app.launch()
    func setQuiet(_ enabled: Bool) {
      app.tabBars.buttons["Get Help"].tap()
      let toggle = app.switches["Pause my routine Jarvis cues"]
      if !toggle.exists { app.buttons["School emergency help"].tap() }
      if toggle.frame.midY > app.frame.maxY - 160 { app.swipeUp() }
      XCTAssertTrue(
        toggle.isEnabled,
        "Use a simulator without an active school emergency for the manual quiet switch test.")
      if toggle.value as? String != (enabled ? "1" : "0") {
        toggle.coordinate(withNormalizedOffset: CGVector(dx: 0.92, dy: 0.5)).tap()
      }
      XCTAssertEqual(toggle.value as? String, enabled ? "1" : "0")
      app.tabBars.buttons["Check In"].tap()
    }
    setQuiet(false)
    app.buttons["Start check-in"].tap()
    let allow = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.buttons["Allow"]
    if allow.waitForExistence(timeout: 3) { allow.tap() }
    XCTAssertTrue(
      app.staticTexts["Local reminder scheduled"].firstMatch.waitForExistence(timeout: 5))

    setQuiet(true)
    XCTAssertTrue(
      app.staticTexts["Local cues paused for school emergency"].firstMatch.waitForExistence(
        timeout: 6))
    setQuiet(false)
    XCTAssertTrue(
      app.staticTexts["Local reminder scheduled"].firstMatch.waitForExistence(timeout: 6))
    app.buttons["I’m here · finish"].tap()
  }

  func testTypedSchoolReportOffersImmediateSilentHelp() throws {
    let app = XCUIApplication()
    app.launch()
    app.tabBars.buttons["Guard"].tap()
    let input = app.textFields["What are you noticing?"].firstMatch
    input.tap()
    input.typeText("I heard shots at school")
    let action = app.buttons["Read school emergency instructions"]
    XCTAssertTrue(action.waitForExistence(timeout: 5))
    action.tap()
    XCTAssertTrue(
      app.staticTexts["If you hear shots at school"].firstMatch.waitForExistence(timeout: 5))
    XCTAssertTrue(
      app.staticTexts.containing(NSPredicate(format: "label CONTAINS 'text 911 where available'"))
        .firstMatch.exists)
  }

  func testVerifiedDistrictDrill() throws {
    let env = ProcessInfo.processInfo.environment
    let stage = env["JARVIS_TEST_SCHOOL_STAGE"] ?? ""
    try XCTSkipUnless(
      ["connected", "offline", "cleared"].contains(stage),
      "Run against the fictional district exercise.")
    let app = XCUIApplication()
    app.launch()
    app.tabBars.buttons["Get Help"].tap()
    if stage == "connected" {
      app.buttons["Get help here"].tap()
      let field = app.secureTextFields["Institution access link"]
      field.tap()
      field.typeText(try XCTUnwrap(env["JARVIS_TEST_SCHOOL_LINK"]))
      app.buttons["Connect institution"].tap()
      XCTAssertTrue(
        app.staticTexts["Stay with your practice teacher."].firstMatch.waitForExistence(timeout: 12)
      )
      capture(app, "SchoolStudent")
      app.tabBars.buttons["Guard"].tap()
      XCTAssertTrue(app.buttons["schoolAlertBanner"].firstMatch.exists)
      app.buttons["Rescue call"].tap()
      app.buttons["Ring now"].tap()
      XCTAssertTrue(
        app.staticTexts["Rescue cues are paused during school quiet mode."].waitForExistence(
          timeout: 4))
    } else {
      app.buttons["School emergency help"].tap()
      if stage == "offline" {
        XCTAssertTrue(
          app.staticTexts["Stay with your practice teacher."].firstMatch.waitForExistence(
            timeout: 8))
        XCTAssertTrue(
          app.staticTexts.containing(
            NSPredicate(format: "label CONTAINS 'official all-clear is still outstanding'")
          ).firstMatch.exists)
        capture(app, "SchoolOffline")
      } else {
        XCTAssertTrue(
          app.staticTexts["Your teacher will help you finish the drill."].firstMatch
            .waitForExistence(timeout: 18))
        XCTAssertFalse(app.buttons["schoolAlertBanner"].exists)
        capture(app, "SchoolClear")
      }
    }
  }

  func testInstitutionWorkflows() throws {
    let raw = ProcessInfo.processInfo.environment["JARVIS_TEST_CAMPUS"] ?? ""
    try XCTSkipIf(raw.isEmpty, "Use the disposable institution drill.")
    let links = try JSONDecoder().decode([String: String].self, from: Data(raw.utf8))
    let app = XCUIApplication()
    app.launch()
    app.tabBars.buttons["Get Help"].tap()
    app.buttons["Get help here"].tap()
    if app.buttons["Disconnect"].firstMatch.exists {
      app.buttons["Disconnect"].firstMatch.tap()
      app.buttons["Disconnect institution"].tap()
    }
    for role in [
      "elementary", "middle", "high", "college", "responder", "hospital_staff", "patient",
    ] {
      let field = app.secureTextFields["Institution access link"]
      XCTAssertTrue(field.waitForExistence(timeout: 5))
      field.tap()
      field.typeText(try XCTUnwrap(links[role]))
      app.buttons["Connect institution"].tap()
      let card = app.buttons["Show a private message"]
      XCTAssertTrue(card.waitForExistence(timeout: 10))
      let shot = XCTAttachment(screenshot: app.screenshot())
      shot.name = "Campus-" + role
      shot.lifetime = .keepAlways
      add(shot)
      if role == "college" {
        let escort = app.buttons.containing(.staticText, identifier: "Walking escort").firstMatch
        if !escort.isHittable { app.swipeUp() }
        escort.tap()
        let preview = app.buttons["Preview recipient and message"]
        app.swipeUp()
        XCTAssertTrue(preview.isHittable)
        preview.tap()
        let send = app.buttons["Send request"]
        XCTAssertTrue(send.waitForExistence(timeout: 5))
        send.tap()
        XCTAssertTrue(card.waitForExistence(timeout: 8))
        app.swipeUp()
        XCTAssertTrue(app.staticTexts["Sent · awaiting a responder"].waitForExistence(timeout: 6))
        app.swipeDown()
      }
      if role == "patient" {
        card.tap()
        XCTAssertTrue(
          app.staticTexts["I would like to speak with a member of staff privately."].exists)
        app.buttons["Done"].tap()
      }
      app.buttons["Disconnect"].firstMatch.tap()
      app.buttons["Disconnect institution"].tap()
    }
  }
  private func capture(_ app: XCUIApplication, _ name: String) {
    let attachment = XCTAttachment(screenshot: app.screenshot())
    attachment.name = "Situations-" + name
    attachment.lifetime = .keepAlways
    add(attachment)
  }

  func testDelayedRescueAfterReturningToApp() throws {
    let app = XCUIApplication()
    app.launch()
    app.tabBars.buttons["Get Help"].tap()
    app.buttons["Rescue call"].tap()
    app.buttons["rescueDelay"].tap()
    app.buttons["In 10 seconds"].tap()
    app.buttons["Schedule call cue"].tap()
    let allow = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.buttons["Allow"]
    if allow.waitForExistence(timeout: 2) { allow.tap() }
    XCTAssertTrue(app.buttons["Cancel scheduled cue"].waitForExistence(timeout: 3))
    app.buttons["Cancel scheduled cue"].tap()
    XCTAssertTrue(app.buttons["Schedule call cue"].exists)
    app.buttons["Schedule call cue"].tap()
    XCTAssertTrue(app.buttons["Cancel scheduled cue"].waitForExistence(timeout: 3))
    XCUIDevice.shared.press(.home)
    Thread.sleep(forTimeInterval: 11)
    app.activate()
    XCTAssertTrue(app.buttons["Answer cue"].waitForExistence(timeout: 5))
    app.buttons["Decline cue"].tap()
    XCTAssertTrue(app.tabBars.buttons["Get Help"].exists)
  }

  func testSituationsWalkthrough() throws {
    let app = XCUIApplication()
    app.launch()
    app.tabBars.buttons["Get Help"].tap()
    app.buttons["Help me leave"].tap()
    XCTAssertTrue(app.buttons["Open route in Maps"].exists)
    XCTAssertFalse(app.buttons["Open route in Maps"].isEnabled)
    capture(app, "leave")
    app.buttons["Choose a safe contact today"].tap()
    app.buttons["Choose nobody today"].tap()
    XCTAssertTrue(app.staticTexts["Saved on this iPhone."].exists)
    capture(app, "contact")
    app.navigationBars.buttons.element(boundBy: 0).tap()
    app.buttons["Rescue call"].tap()
    app.buttons["Virtual host"].tap()
    app.buttons["Ring now"].tap()
    let answer = app.buttons["Answer cue"]
    XCTAssertTrue(answer.waitForExistence(timeout: 5))
    answer.tap()
    XCTAssertTrue(app.staticTexts["Call companion"].exists)
    capture(app, "rescue")
    app.buttons["Next line"].tap()
    app.buttons["End call cue"].tap()
    XCTAssertTrue(app.tabBars.buttons["Timeline"].waitForExistence(timeout: 5))
    app.tabBars.buttons["Timeline"].tap()
    app.buttons["Private notes"].tap()
    let samples = [
      ("A message arrived after I asked for space.", "Message"),
      ("Then my phone rang.", "Phone"),
    ]
    for (sample, channel) in samples {
      app.buttons["Add private note"].tap()
      app.buttons["observationChannel"].tap()
      app.buttons[channel].tap()
      let body = app.textViews["Observation"]
      body.tap()
      body.typeText(sample)
      app.buttons["Save"].tap()
    }
    app.buttons["Review repeated encounters"].tap()
    app.buttons["Create a private review"].tap()
    let title = app.textFields["Review name"]
    title.tap()
    title.typeText("Two contacts after a request")
    for (sample, _) in samples {
      app.buttons.containing(.staticText, identifier: sample).firstMatch.tap()
    }
    app.buttons["Save"].tap()
    app.buttons["Two contacts after a request"].firstMatch.tap()
    XCTAssertTrue(app.buttons["Edit linked observations"].exists)
    capture(app, "review")
    app.buttons["Preview a question for Guard"].tap()
    XCTAssertTrue(app.alerts.firstMatch.exists)
    XCTAssertFalse(
      app.alerts.firstMatch.staticTexts.containing(
        NSPredicate(format: "label CONTAINS %@", samples[0].0)
      ).firstMatch.exists)
    app.buttons["Cancel"].tap()
  }
  func testFieldDrillWalkthrough() throws {
    let app = XCUIApplication()
    app.launch()
    func capture(_ name: String) {
      let attachment = XCTAttachment(screenshot: app.screenshot())
      attachment.name = "Walkthrough-" + name
      attachment.lifetime = .keepAlways
      add(attachment)
    }
    let library = app.buttons["Explore field drills"]
    try XCTSkipUnless(
      library.waitForExistence(timeout: 5), "Run the gallery with a fresh simulator")
    capture("console")
    library.tap()
    for (name, slug) in [
      ("Missed check-in", "timer"), ("DNA Lounge briefing", "venue"),
      ("Nightlife arrival", "arrival"), ("Leaving a parking lot", "conversation"),
    ] {
      app.buttons[name].tap()
      XCTAssertTrue(app.navigationBars[name].waitForExistence(timeout: 3))
      capture(slug)
      if slug == "timer" {
        app.buttons["+5 min"].tap()
        XCTAssertTrue(
          app.staticTexts.containing(
            NSPredicate(format: "label CONTAINS %@", "Five minutes have passed")
          ).firstMatch.exists)
      }
      app.navigationBars.buttons.element(boundBy: 0).tap()
    }
    app.tabBars.buttons["Guard"].tap()
    XCTAssertTrue(app.buttons["Dictate"].waitForExistence(timeout: 5))
    capture("guard")
  }

  func testHouseholdDrill() throws {
    let app = XCUIApplication()
    app.launch()
    let drill = app.buttons["Preview household drill"]
    try XCTSkipUnless(drill.waitForExistence(timeout: 5), "This simulator has a paired household.")
    drill.tap()
    XCTAssertTrue(app.staticTexts["Simulated household"].exists)
    app.buttons.containing(.staticText, identifier: "Home battery reserve").firstMatch.tap()
    XCTAssertTrue(app.staticTexts["Battery crossed the 20% reserve."].exists)
  }

  func testPrivateNoteAndLocalCheckIn() throws {
    let app = XCUIApplication()
    app.launch()
    app.tabBars.buttons["Timeline"].tap()
    app.buttons["Private notes"].tap()
    app.buttons["Add private note"].tap()
    let body = app.textViews["Observation"]
    body.tap()
    let observation = "Drill note " + UUID().uuidString.prefix(8)
    body.typeText(observation)
    app.buttons["Save"].tap()
    XCTAssertTrue(app.staticTexts[observation].waitForExistence(timeout: 4))
    app.buttons["Select entries to share"].tap()
    XCTAssertFalse(app.buttons["Share selected entries"].exists)
    app.buttons.containing(.staticText, identifier: observation).firstMatch.tap()
    XCTAssertTrue(app.buttons["Share selected entries"].exists)
    app.buttons["Done"].tap()
    app.tabBars.buttons["Check In"].tap()
    if app.buttons["Cancel check-in"].exists { app.buttons["Cancel check-in"].tap() }
    app.buttons["Start check-in"].tap()
    let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
    let allow = springboard.alerts.buttons["Allow"]
    if allow.waitForExistence(timeout: 3) { allow.tap() }
    XCTAssertTrue(app.staticTexts["Local reminder scheduled"].waitForExistence(timeout: 5))
    app.terminate()
    app.launch()
    app.tabBars.buttons["Check In"].tap()
    app.buttons["Extend 15 minutes"].tap()
    app.buttons["I’m here · finish"].tap()
    XCTAssertTrue(app.buttons["Start check-in"].waitForExistence(timeout: 5))
  }

  // Optional integration case. Use a disposable service and a non-production token.
  func testPairedService() throws {
    let link = try XCTUnwrap(ProcessInfo.processInfo.environment["JARVIS_TEST_PAIR"] ?? "")
    try XCTSkipIf(link.isEmpty, "Set TEST_RUNNER_JARVIS_TEST_PAIR to a disposable pairing link.")
    let app = XCUIApplication()
    app.launch()
    app.buttons["Connection settings"].tap()
    if app.buttons["Disconnect device"].exists {
      try XCTSkipUnless(app.staticTexts["127.0.0.1"].exists, "A different household is paired.")
      app.buttons["Disconnect device"].tap()
      app.buttons["Disconnect"].tap()
    }
    let field = app.secureTextFields["Private pairing link"]
    field.tap()
    field.typeText(link)
    app.buttons["Pair with Mac"].tap()
    XCTAssertTrue(app.staticTexts["Live"].waitForExistence(timeout: 18), app.debugDescription)
    XCTAssertTrue(app.staticTexts["Simulated household"].exists)
    app.tabBars.buttons["Timeline"].tap()
    app.buttons.containing(.staticText, identifier: "Home battery reserve").firstMatch.tap()
    XCTAssertTrue(app.staticTexts["Battery crossed the 20% reserve."].exists)

    if ProcessInfo.processInfo.environment["JARVIS_SENSOR_TEST"] == "1" {
      app.tabBars.buttons["Check In"].tap()
      app.buttons["checkInContact"].tap()
      app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Text Simulated contact"))
        .firstMatch.tap()
      let visual = app.switches["Enable visual and sound report button"].firstMatch
      if !visual.isHittable { app.swipeUp() }
      visual.switches.firstMatch.exists ? visual.switches.firstMatch.tap() : visual.tap()
      app.buttons["Start check-in"].tap()
      app.buttons["Authorize and start"].tap()
      let allow = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.buttons["Allow"]
      if allow.waitForExistence(timeout: 2) { allow.tap() }
      XCTAssertTrue(app.staticTexts["Local reminder scheduled"].waitForExistence(timeout: 6))
      app.tabBars.buttons["Guard"].tap()
      let report = app.buttons["Report a visual concern to my Mac and contact"]
      if !report.isHittable { app.swipeUp() }
      report.tap()
      let notify = app.buttons["Notify now"].firstMatch
      XCTAssertTrue(notify.waitForExistence(timeout: 5))
      let attachment = XCTAttachment(screenshot: app.screenshot())
      attachment.name = "Walkthrough-sensor"
      attachment.lifetime = .keepAlways
      add(attachment)
      notify.tap()
      app.tabBars.buttons["Check In"].tap()
      app.swipeUp()
      XCTAssertTrue(
        app.staticTexts.containing(
          NSPredicate(format: "label CONTAINS %@", "SMS submission failed")
        ).firstMatch.waitForExistence(timeout: 22), app.debugDescription)
      app.swipeDown()
      app.buttons["Review trip recipient"].tap()
      app.buttons["Preview trip change"].tap()
      app.alerts.buttons["Apply to this trip"].tap()
      XCTAssertTrue(
        app.staticTexts["Last confirmed recipient · Nobody"].waitForExistence(timeout: 7))
      app.navigationBars.buttons.element(boundBy: 0).tap()
      XCTAssertTrue(app.staticTexts["Nobody receives trip texts"].waitForExistence(timeout: 5))
      app.buttons["I’m here · finish"].tap()
    }

    if ProcessInfo.processInfo.environment["JARVIS_DRILL_DROP"] == "1" {
      app.tabBars.buttons["Check In"].tap()
      app.buttons["checkInDuration"].tap()
      app.buttons["1 min"].tap()
      app.buttons["Start check-in"].tap()
      let allow = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.buttons["Allow"]
      if allow.waitForExistence(timeout: 2) { allow.tap() }
      XCTAssertTrue(app.staticTexts["Local reminder scheduled"].waitForExistence(timeout: 5))
      print("JARVIS_DRILL_DROP_NOW")
      app.tabBars.buttons["Now"].tap()
      XCTAssertTrue(app.staticTexts["Offline"].waitForExistence(timeout: 20))
      XCTAssertTrue(app.staticTexts["Simulated household"].exists)
      app.tabBars.buttons["Check In"].tap()
      XCTAssertTrue(app.staticTexts["Reminder posted on this iPhone"].waitForExistence(timeout: 78))
      XCTAssertTrue(app.staticTexts["Only this iPhone will remind you."].exists)
      app.buttons["I’m here · finish"].tap()
    }

  }
}
