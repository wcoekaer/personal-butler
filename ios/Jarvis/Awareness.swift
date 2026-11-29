import CryptoKit
import Foundation

enum VisitKind: String, CaseIterable, Codable {
  case venue = "Concert or event"
  case clinic = "Clinic or hospital"
  case campus = "Campus"
  case other = "Other building"

  var arrivalPrompt: String {
    switch self {
    case .venue:
      return
        "While you’re stopped, find two ways out you could use. Agree where to meet if you get separated."
    case .clinic:
      return
        "Ask reception which way out works for you on this floor. You can show the question on your phone."
    case .campus: return "Locate the staffed desk and ask which marked exit you can use from here."
    case .other: return "Find a marked exit you can use. Ask staff where a second route leads."
    }
  }
}

enum VisitDetail: String, CaseIterable, Codable {
  case meeting = "Meeting point"
  case firstExit = "First exit"
  case secondExit = "Another usable exit"
  case staff = "Staff or first aid"
}

enum DetailSource: String, CaseIterable, Codable {
  case planned = "Unverified"
  case observed = "I checked"
  case staff = "Staff confirmed"
  case reply = "Recipient reply"
}

struct ArrivalDetail: Codable, Equatable {
  var text: String
  var source: DetailSource
  var who: String
  var time: Date
  var attribution: String {
    switch source {
    case .planned: return "Unverified"
    case .observed: return "Checked by you"
    case .staff: return "Confirmed by " + who
    case .reply: return "Confirmed through the pickup reply link"
    }
  }
}

enum Attention: String, CaseIterable, Codable {
  case elsewhere = "My attention is elsewhere"
  case relaxed = "Relaxed awareness"
  case focused = "Focused on a concern"
  case
    alert = "I need help now"
  case overwhelmed = "I feel overwhelmed"
  var colorName: String {
    switch self {
    case .elsewhere: return "White"
    case .relaxed: return "Yellow"
    case .focused: return "Orange"
    case .alert: return "Red"
    case .overwhelmed: return "Black"
    }
  }
  var icon: String {
    switch self {
    case .elsewhere: return "cloud"
    case .relaxed: return "eye"
    case .focused: return "scope"
    case .alert: return "exclamationmark.circle"
    case .overwhelmed: return "hand.raised"
    }
  }
  var style: String {
    switch self {
    case .overwhelmed, .alert: return "one_step"
    case .focused, .elsewhere: return "brief"
    case .relaxed: return "standard"
    }
  }
}

enum ColorModel: String, CaseIterable, Codable {
  case words = "Words only"
  case four = "Four colors"
  case five = "Five colors"
}

enum ChangeKind: String, CaseIterable, Codable {
  case pickup = "Pickup moved"
  case access = "Route or entrance changed"
  case separation = "We got separated"
  case other = "Another change"
  var options: [String] {
    switch self {
    case .pickup: return ["Propose a new meeting point", "Call my chosen contact"]
    case .access: return ["Ask staff for a usable route", "Call reception from here"]
    case .separation: return ["Check the agreed meeting point", "Message my companion"]
    case .other: return ["Ask someone on staff", "Contact my chosen person"]
    }
  }
}

struct PlanChange: Codable, Equatable, Identifiable {
  let id: UUID
  let kind: ChangeKind
  let observation: String
  var nextStep: String?
  var finished = false
}

struct PickupProposal: Codable, Equatable, Identifiable {
  enum Confirmation: String, Codable { case pending, local, recipient }
  var id: Int { revision }
  let revision: Int
  let original: String
  let point: String
  let key: String
  var status = Confirmation.pending
  var confirmedAt: Date?
  var submitted = false
  var linkOwner: String?
  var linkUntil: Date?
  var message: String {
    "Our pickup point changed. Can you meet me at " + point + "? Please confirm."
  }
}

struct AwarenessVisit: Codable, Identifiable, Equatable {
  var id = UUID()
  let name: String
  let kind: VisitKind
  var details: [String: ArrivalDetail] = [:]
  var deferred = false
  var change: PlanChange?
  var proposal: PickupProposal?
  var revision = 0
  var meetingPoint: String { details[VisitDetail.meeting.rawValue]?.text ?? "" }
}

struct PickupRetirement: Codable, Equatable {
  let visit: UUID
  let revision: Int
  let owner: String
  let until: Date
}

struct AwarenessState: Codable, Equatable {
  var visit: AwarenessVisit?
  var heldDestination: String?
  var attention = Attention.relaxed
  var colors = ColorModel.words
  var retirements: [PickupRetirement] = []
}

struct PickupReceipt: Decodable {
  let status: String
  let at, expires: Double?
  let url: URL?
}

@MainActor
final class AwarenessStore: ObservableObject {
  @Published private(set) var state = AwarenessState()
  @Published var issue = ""
  private var loaded = false
  private let filename: String
  init(filename: String = "personal-awareness") {
    self.filename = filename
    load()
  }
  func load() {
    do {
      state = try Storage.load(AwarenessState.self, filename) ?? AwarenessState()
      loaded = true
      issue = ""
    } catch {
      loaded = false
      issue = "Could not read your saved visit. Unlock your iPhone and try again."
    }
  }
  @discardableResult private func save(_ update: (inout AwarenessState) -> Void) -> Bool {
    if !loaded { load() }
    guard loaded else { return false }
    var value = state
    update(&value)
    value.retirements.removeAll { $0.until < .now }
    do {
      try Storage.save(value, filename)
      state = value
      issue = ""
      return true
    } catch {
      issue = "Your change could not be saved on this iPhone."
      return false
    }
  }
  static func clean(_ text: String) -> String {
    text.trimmingCharacters(in: .whitespacesAndNewlines)
  }
  static func retire(_ visit: AwarenessVisit?, in state: inout AwarenessState) {
    guard let visit, let p = visit.proposal, let owner = p.linkOwner else { return }
    let item = PickupRetirement(
      visit: visit.id, revision: p.revision, owner: owner,
      until: p.linkUntil ?? .now.addingTimeInterval(7200))
    if !state.retirements.contains(item) { state.retirements.append(item) }
  }
  @discardableResult func start(_ name: String, kind: VisitKind) -> Bool {
    let name = Self.clean(name)
    guard state.visit == nil, !name.isEmpty, name.count <= 160 else { return false }
    return save {
      $0.visit = AwarenessVisit(name: name, kind: kind)
      $0.heldDestination = nil
    }
  }
  func end() {
    save { value in
      Self.retire(value.visit, in: &value)
      value.visit = nil
    }
  }
  func feel(_ attention: Attention) { save { $0.attention = attention } }
  func model(_ colors: ColorModel) { save { $0.colors = colors } }
  func holdUpcoming(_ name: String?) { save { $0.heldDestination = name } }
  var arrivalHeld: Bool { state.visit?.deferred == true || state.heldDestination != nil }
  func resumeArrival() {
    save {
      $0.visit?.deferred = false
      $0.heldDestination = nil
    }
  }
  func deferArrival(_ value: Bool) { save { $0.visit?.deferred = value } }

  @discardableResult func record(
    _ field: VisitDetail, text: String, source: DetailSource, who: String, visit: UUID
  ) -> Bool {
    let text = Self.clean(text)
    let who = Self.clean(who)
    guard state.visit?.id == visit, !text.isEmpty, text.count <= 300,
      source != .staff || (!who.isEmpty && who.count <= 100)
    else { return false }
    return save { s in
      if field == .meeting, s.visit?.proposal != nil {
        Self.retire(s.visit, in: &s)
        s.visit?.proposal = nil
        if s.visit?.change?.kind == .pickup { s.visit?.change = nil }
      }
      s.visit?.details[field.rawValue] = ArrivalDetail(
        text: text, source: source, who: source == .staff ? who : "", time: .now)
    }
  }
  @discardableResult func change(
    _ kind: ChangeKind, observation: String, point: String, visit: UUID
  ) -> Bool {
    let observation = Self.clean(observation)
    let point = Self.clean(point)
    guard let current = state.visit, current.id == visit, observation.count <= 500,
      !observation.isEmpty
    else { return false }
    if kind == .pickup && (point.isEmpty || point.count > 220) { return false }
    return save { s in
      s.visit?.change = PlanChange(id: UUID(), kind: kind, observation: observation)
      if kind == .pickup {
        Self.retire(current, in: &s)
        let version = current.revision + 1
        s.visit?.revision = version
        let key = (UUID().uuidString + UUID().uuidString).replacingOccurrences(of: "-", with: "")
        s.visit?.proposal = PickupProposal(
          revision: version, original: current.meetingPoint, point: point, key: key)
      }
    }
  }
  func updateChange(_ id: UUID, next: String?, finished: Bool = false) {
    guard state.visit?.change?.id == id else { return }
    save {
      $0.visit?.change?.nextStep = next
      $0.visit?.change?.finished = finished
    }
  }
  func alterPickup(_ visit: UUID, _ revision: Int, _ change: (inout PickupProposal) -> Void) {
    guard state.visit?.id == visit, var proposal = state.visit?.proposal,
      proposal.revision == revision
    else { return }
    change(&proposal)
    save { $0.visit?.proposal = proposal }
  }
  func confirm(_ visit: UUID, revision: Int, by: PickupProposal.Confirmation, at: Date = .now) {
    guard let v = state.visit, v.id == visit, let p = v.proposal, p.revision == revision,
      p.status == .pending, by != .pending
    else { return }
    save { s in
      if by == .local { Self.retire(v, in: &s) }
      s.visit?.proposal?.status = by
      s.visit?.proposal?.confirmedAt = at
      s.visit?.details[VisitDetail.meeting.rawValue] = ArrivalDetail(
        text: p.point, source: by == .recipient ? .reply : .observed, who: "", time: at)
      if s.visit?.change?.kind == .pickup { s.visit?.change?.finished = true }
    }
  }
  @discardableResult func refreshReplies(using phone: CompanionStore) async -> String {
    guard let owner = phone.pickupOwner, phone.state.pickup_replies == true else {
      return "Connect to the Mac that issued the link to check for a reply."
    }
    for old in state.retirements where old.owner == owner {
      do {
        let _: PickupReceipt = try await phone.api(
          "v1/pickup",
          ["visit": old.visit.uuidString, "revision": old.revision, "action": "withdraw"])
        save { $0.retirements.removeAll { $0 == old } }
      } catch { return "Could not reach the Mac. Agreement is still unconfirmed." }
    }
    guard let v = state.visit, let p = v.proposal, p.status == .pending, p.linkOwner == owner else {
      return "No pending reply link for this visit."
    }
    do {
      let r: PickupReceipt = try await phone.api(
        "v1/pickup", ["action": "status", "visit": v.id.uuidString, "revision": p.revision])
      if r.status == "confirmed", let at = r.at {
        confirm(v.id, revision: p.revision, by: .recipient, at: Date(timeIntervalSince1970: at))
      }
      if r.status == "expired" {
        return "The reply link expired. Confirm directly or propose a new pickup."
      }
      if r.status == "unavailable" { return "This Mac has no current link for the proposal." }
      return r.status == "confirmed" ? "Reply received." : "Mac checked · awaiting a reply."
    } catch { return "Could not reach the Mac. Agreement is still unconfirmed." }
  }

  func replyLink(for v: AwarenessVisit, using phone: CompanionStore) async throws -> URL {
    guard let p = v.proposal, state.visit?.id == v.id,
      state.visit?.proposal?.revision == p.revision, state.visit?.proposal?.status == .pending,
      let owner = phone.pickupOwner, p.linkOwner == nil || owner == p.linkOwner
    else { throw ClientError("Open the current proposal with its paired Mac.") }
    let until = p.linkUntil ?? Date().addingTimeInterval(7200)
    alterPickup(v.id, p.revision) {
      $0.linkOwner = owner
      $0.linkUntil = until
    }
    guard state.visit?.proposal?.linkOwner == owner else { throw ClientError(issue) }
    let r: PickupReceipt = try await phone.api(
      "v1/pickup",
      [
        "action": "offer", "visit": v.id.uuidString, "revision": p.revision, "key": p.key,
        "until": until.timeIntervalSince1970,
      ])
    guard state.visit?.id == v.id, state.visit?.proposal?.revision == p.revision,
      state.visit?.proposal?.status == .pending, phone.pickupOwner == owner
    else { throw ClientError("This proposal changed.") }
    if r.status == "confirmed", let at = r.at {
      confirm(v.id, revision: p.revision, by: .recipient, at: Date(timeIntervalSince1970: at))
    }
    guard let url = r.url, url.scheme == "https", url.host != nil, url.fragment == p.key,
      let expiry = r.expires
    else {
      throw ClientError(
        "The link has expired or already received a reply. Review the current pickup.")
    }
    alterPickup(v.id, p.revision) { $0.linkUntil = Date(timeIntervalSince1970: expiry) }
    return url
  }
}
