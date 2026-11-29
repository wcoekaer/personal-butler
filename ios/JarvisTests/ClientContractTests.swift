import XCTest

@testable import Jarvis

final class ClientContractTests: XCTestCase {
  @MainActor
  func testAwarenessVisitSurvivesRelaunchAndRequiresMatchingPickupAgreement() throws {
    let file = "awareness-test-" + UUID().uuidString
    defer { try? Storage.remove(file) }
    let guardStore = AwarenessStore(filename: file)
    guardStore.holdUpcoming("Harbor Hall")
    XCTAssertTrue(guardStore.arrivalHeld)
    XCTAssertTrue(guardStore.start("Harbor Hall", kind: .venue))
    let id = try XCTUnwrap(guardStore.state.visit?.id)
    XCTAssertFalse(guardStore.arrivalHeld)
    XCTAssertFalse(
      guardStore.record(.firstExit, text: "Side door", source: .staff, who: " ", visit: id))
    XCTAssertTrue(
      guardStore.record(.firstExit, text: "Side door", source: .staff, who: "Usher", visit: id))
    XCTAssertTrue(guardStore.record(.meeting, text: "Lobby", source: .observed, who: "", visit: id))
    guardStore.deferArrival(true)
    guardStore.feel(.focused)
    guardStore.model(.five)
    XCTAssertTrue(
      guardStore.change(.pickup, observation: "Lobby closed", point: "Ticket desk", visit: id))
    guardStore.alterPickup(id, 1) { $0.submitted = true }
    let again = AwarenessStore(filename: file)
    XCTAssertTrue(again.arrivalHeld)
    XCTAssertEqual(
      again.state.visit?.details[VisitDetail.firstExit.rawValue]?.attribution, "Confirmed by Usher")
    XCTAssertEqual(again.state.attention.style, "brief")
    XCTAssertEqual(again.state.colors, .five)
    XCTAssertEqual(again.state.visit?.proposal?.status, .pending)
    XCTAssertEqual(again.state.visit?.meetingPoint, "Lobby")
    again.resumeArrival()
    XCTAssertTrue(
      again.change(.pickup, observation: "The desk closed too", point: "Reception", visit: id))
    again.confirm(id, revision: 1, by: .recipient)
    XCTAssertEqual(again.state.visit?.proposal?.status, .pending)
    again.confirm(id, revision: 2, by: .recipient)
    again.confirm(id, revision: 2, by: .local)
    XCTAssertEqual(again.state.visit?.proposal?.status, .recipient)
    XCTAssertEqual(again.state.visit?.meetingPoint, "Reception")
    XCTAssertEqual(again.state.visit?.details[VisitDetail.meeting.rawValue]?.source, .reply)
    again.end()
    XCTAssertNil(AwarenessStore(filename: file).state.visit)
  }

  @MainActor
  func testAwarenessChangeFollowupAndGuardRouting() throws {
    let file = "awareness-test-" + UUID().uuidString
    defer { try? Storage.remove(file) }
    let state = AwarenessStore(filename: file)
    XCTAssertTrue(state.start("Clinic", kind: .clinic))
    let id = try XCTUnwrap(state.state.visit?.id)
    XCTAssertTrue(GuardView.isChange("The lobby where my ride was meeting me just closed"))
    XCTAssertEqual(GuardView.changeKind("The accessible entrance is blocked"), .access)
    XCTAssertFalse(GuardView.isChange("When does my ride arrive?"))
    XCTAssertTrue(
      state.change(.access, observation: "The entrance has stairs.", point: "", visit: id))
    let change = try XCTUnwrap(state.state.visit?.change)
    state.updateChange(change.id, next: change.kind.options[0])
    state.updateChange(change.id, next: nil)
    XCTAssertNil(state.state.visit?.change?.nextStep)
    state.updateChange(change.id, next: change.kind.options[1], finished: true)
    XCTAssertEqual(state.state.visit?.change?.finished, true)
    XCTAssertEqual(Attention.overwhelmed.style, "one_step")
    XCTAssertTrue(
      GuardView.offlineVisitReply("Which exit is step-free?", visit: state.state.visit)?.contains(
        "staff") == true)
    XCTAssertTrue(
      GuardView.offlineVisitReply("I need help now", visit: nil)?.contains("emergency call") == true
    )
  }

  @MainActor
  func testSchoolEmergencyUsesLocalHelpAndQuietRescue() async {
    XCTAssertTrue(SchoolHelp.matches("I heard shots at school", school: false))
    XCTAssertTrue(SchoolHelp.matches("There is a shooter", school: true))
    XCTAssertFalse(SchoolHelp.matches("When is the school concert?", school: true))
    XCTAssertFalse(SchoolHelp.matches("Are flu shots available at school?", school: true))
    XCTAssertTrue(SchoolHelp.matches("There is gunfire on campus", school: false))
    let rescue = RescueSession()
    rescue.setQuiet(true)
    await rescue.schedule(delay: 0, video: false)
    XCTAssertEqual(rescue.stage, .idle)
    XCTAssertTrue(rescue.error.contains("paused"))
    rescue.setQuiet(false)
    await rescue.schedule(delay: 0, video: false)
    XCTAssertEqual(rescue.stage, .waiting)
    rescue.end()
  }

  @MainActor
  func testInstitutionAndRadioConnections() throws {
    let key = String(repeating: "x", count: 43) + "." + String(repeating: "a", count: 64)
    XCTAssertThrowsError(try CampusStore.parse("https://example.test/#" + key))
    XCTAssertThrowsError(try Pairing("https://example.test/campus/#" + key))
    XCTAssertEqual(
      try CampusStore.parse("https://example.test/campus/#" + key).base.host, "example.test")
    XCTAssertEqual(CampusRole.all.count, 8)
    let base = "https://example.pss.example.oci.oraclecloud.com"
    XCTAssertNotNil(RadioDestination(endpoint: base + "/ui/", channel: "Escort team").url)
    for bad in [
      base + "/api/", base + "/ui/?token=sample", base + "/ui/#key", "https://example.test/ui/",
    ] {
      XCTAssertNil(RadioDestination(endpoint: bad, channel: "Escort team").url)
    }
    XCTAssertNil(RadioDestination(endpoint: base + "/ui/", channel: " ").url)
  }
  @MainActor
  func testPrivateChoicesRoutesAndLinkedObservations() throws {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = try XCTUnwrap(TimeZone(identifier: "America/Los_Angeles"))
    let start = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-11-01T07:00:00Z"))
    let choice = DailyContact(number: "", now: start, calendar: calendar)
    XCTAssertEqual(choice.expires.timeIntervalSince(start), 25 * 3600)
    XCTAssertFalse(choice.active(at: choice.expires))
    XCTAssertEqual(DailyContact.normalized("+1 (202) 555-0142"), "+12025550142")
    XCTAssertNil(DailyContact.normalized("1234567;123"))
    let place = "A & B / #2"
    let url = try XCTUnwrap(LeaveView.route(place, mode: "r"))
    XCTAssertEqual(
      URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first?.value, place)
    XCTAssertNil(LeaveView.route("  ", mode: "d"))
    var first = Note(at: start, text: "private observation", expires: nil)
    let old = try JSONDecoder().decode(Note.self, from: JSONEncoder().encode(first))
    XCTAssertNil(old.reviews)
    first.channel = "Phone"
    let second = Note(
      at: start.addingTimeInterval(3600), text: "another private note", channel: "Message")
    let unrelated = Note(text: "unrelated")
    let expired = Note(at: start, text: "expired", expires: start)
    let link = ReviewLink(title: "My review")
    let notes = EncounterSummary.assign(
      [second, unrelated, first, expired], link: link,
      selected: [first.id, second.id, expired.id])
    let rows = EncounterSummary.rows(notes, link: link, at: start)
    XCTAssertEqual(rows.map(\.id), [first.id, second.id])
    let summary = EncounterSummary.changes(rows).joined()
    XCTAssertTrue(summary.contains("Phone") && summary.contains("Message"))
    XCTAssertFalse(summary.contains("private") || summary.contains("unrelated"))
    XCTAssertFalse(
      EncounterSummary.assign(notes, link: link, selected: []).contains { $0.reviews != nil })
  }

  @MainActor
  func testRescueCueEndsOnBackgroundAndDismissal() async {
    let session = RescueSession()
    session.end()
    session.resume()
    await session.schedule(delay: 0, video: true)
    XCTAssertEqual(session.stage, .ringing)
    session.answer()
    XCTAssertEqual(session.stage, .conversation)
    session.advance()
    XCTAssertEqual(session.line, 1)
    session.background()
    XCTAssertEqual(session.stage, .idle)
    XCTAssertNil(session.cue)
    session.resume()
    await session.schedule(delay: 0, video: false)
    session.end()
    XCTAssertEqual(session.stage, .idle)
  }
  func testImpactAndSoundClassification() {
    var filter = ImpactFilter()
    for i in 0..<10 { XCTAssertNil(filter.sample(x: 0, y: 0, z: 1, time: Double(i) / 50)) }
    XCTAssertNil(filter.sample(x: 0, y: 0, z: 0.12, time: 1))
    XCTAssertNil(filter.sample(x: 0, y: 0, z: 0.15, time: 1.08))
    XCTAssertEqual(filter.sample(x: 2.5, y: 0, z: 0, time: 1.14)?.0, "drop")
    XCTAssertNil(filter.sample(x: 0, y: 0, z: 0, time: 2))
    XCTAssertNil(filter.sample(x: 0, y: 0, z: 0, time: 2.1))
    XCTAssertNil(filter.sample(x: 2.7, y: 0, z: 0, time: 5))
    XCTAssertEqual(filter.sample(x: 0, y: -4.3, z: 0, time: 6)?.0, "impact")
    XCTAssertEqual(SensorKind.sound("gunshot_gunfire"), "bang")
    XCTAssertEqual(SensorKind.sound("glass breaking"), "glass")
    XCTAssertEqual(SensorKind.sound("screaming"), "voice")
    XCTAssertNil(SensorKind.sound("glass_clink"))
  }

  func testTimerEdgesAndMapsImport() throws {
    let due = Date(timeIntervalSince1970: 10000)
    for (offset, stage) in [
      (-1, PingStage.waiting), (0, .due), (299, .due), (300, .overdue), (599, .overdue),
      (600, .red),
    ] {
      XCTAssertEqual(PingStage.at(due.addingTimeInterval(Double(offset)), due: due), stage)
    }
    XCTAssertEqual(
      SharedPlace.fromMapURL(URL(string: "https://maps.apple.com/?daddr=DNA%20Lounge")!),
      "DNA Lounge")
    XCTAssertNil(SharedPlace.fromMapURL(URL(string: "https://example.com/?q=Wrong")!))
    XCTAssertEqual(Guide.all.count, 6)
    XCTAssertEqual(FieldDrillView.area?.window, "2026-10-24 through 2026-11-22")
  }

  func testPythonMirrorEnvelope() throws {
    // Produced by hud.encrypt_status with a deterministic test nonce and key.
    let mirror = try RemoteMirror(
      "https://example.test/hud/index.html#k=AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    XCTAssertEqual(mirror.file.absoluteString, "https://example.test/hud/status.enc")
    let envelope = Data(
      #"{"v": 1, "iv": "AAECAwQFBgcICQoL", "ct": "PCCgOf_F82Zoercs9ZB_-V9JdKD31EnU"}"#.utf8)
    XCTAssertEqual(try mirror.decrypt(envelope), Data(#"{"v": 1}"#.utf8))
    let wrong = try RemoteMirror(
      "https://example.test/hud/#k=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
    XCTAssertThrowsError(try wrong.decrypt(envelope))
  }

  func testPairingOriginContainsNoSecrets() throws {
    let fragment = String(repeating: "x", count: 43) + "." + String(repeating: "a", count: 64)
    let pair = try Pairing("https://jarvis.local:8791/#" + fragment)
    XCTAssertEqual(pair.base.absoluteString, "https://jarvis.local:8791/")
    XCTAssertThrowsError(try Pairing("http://jarvis.local/#" + fragment))
  }
}
