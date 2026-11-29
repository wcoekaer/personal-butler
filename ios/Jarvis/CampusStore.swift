import CryptoKit
import Foundation

struct CampusRole: Codable, Identifiable {
  let id, name, icon, title, guide, card: String
  let actions: [String]
  static let all: [Self] = {
    guard let url = Bundle.main.url(forResource: "CampusRoles", withExtension: "json"),
      let data = try? Data(contentsOf: url)
    else { return [] }
    return (try? JSONDecoder().decode([Self].self, from: data)) ?? []
  }()
}
struct CampusDirectory: Codable {
  let id, name, verifier, emergency, instructions: String
  let drill: Bool
  let reviewed, valid_until: Double
}
struct CampusService: Codable, Identifiable {
  let id, name, action, hours, accessibility, fallback, mode, instructions: String
  let responders_online: Int
  let routing: String
  let waiting_place: String?
  let staffed_until: Double?
}
struct CampusNotice: Codable, Identifiable {
  let id, issuer, kind, wording: String
  let issued, expires: Double
}
struct SchoolBulletin: Codable, Identifiable {
  let id, phase, issuer, wording: String
  let revision: Int
  let active, drill, office: Bool
  let clear_issuer, clear_wording: String?
  let clear_issued: Double?
  let issued, received, review_at: Double
  static let phases = [
    "emergency": "School emergency", "update": "Official update", "reunification": "Reunification",
    "all_clear": "Official all-clear",
  ]
  var title: String { (drill ? "DRILL · " : "") + (Self.phases[phase] ?? "Official update") }
}

enum SchoolHelp {
  static let roles = ["elementary", "middle", "high", "college", "teacher", "family"]
  static let guidance =
    "Focus on getting to safety. Follow instructions from school staff or first responders."
  static let child =
    "Get to safety. Listen to your teacher or an emergency helper. Tell them what you heard when you can."
  static let calling =
    "In the U.S., call 911 as soon as it is safe. If you cannot safely speak, text 911 where available. Give the school name, your location and what you heard or saw."
  static func matches(_ query: String, school: Bool) -> Bool {
    let q = query.lowercased()
    let place =
      school
      || ["school", "classroom", "campus", "teacher", "student", " at class"].contains(
        where: q.contains)
    return place
      && q.range(
        of:
          #"\b(shooter|gunshots?|gunfire|shots? (?:were |being )?fired|shots rang out|(?:hear|heard|hearing|sounded like) (?:what sounded like |some |several |loud )?(?:shots|gunfire|gunshots?)|(?:has|with|fired|firing|holding) a gun|school shooting|(?:someone|somebody) is shooting|there(?: is|'s|’s) a shooting)\b"#,
        options: .regularExpression) != nil
  }
}
struct CampusRequest: Codable, Identifiable {
  let id, recipient, message, place, status, responder, reply, fallback: String
  let owner: String?
  let reassignable: Bool?
  let created, updated: Double
  var statusLine: String {
    if status == "sent" { return "Sent · awaiting a responder" }
    return (status == "accepted" ? "Accepted by " : "Closed by ") + responder
  }
}
struct CampusAdult: Codable, Identifiable { let id, name: String }
struct CampusMark: Codable, Identifiable {
  let student, name, state, receiver: String
  let revision: Int
  let assistance: Int?
  var id: String { student }
}
struct CampusGroup: Codable, Identifiable {
  let id, name: String
  let roll: String?
  let people: [CampusAdult]
  let marks: [CampusMark]
}
struct CampusState: Codable {
  let site: CampusDirectory
  let actor: String
  let role: CampusRole
  let shared, publisher, staff, on_duty: Bool
  let expires, now: Double
  let services: [CampusService]
  let incidents: [SchoolBulletin]?
  let notices: [CampusNotice]
  var requests, queue: [CampusRequest]
  let groups: [CampusGroup]
}
struct CampusDraft: Codable, Identifiable {
  let id: UUID
  let service, recipient, message, place: String
  let routing: String?
  var payload: [String: Any] {
    [
      "op": "request", "id": id.uuidString, "service": service, "message": message, "place": place,
      "confirmed": true, "routing": routing ?? "",
    ]
  }
}
struct CampusObservation: Codable, Identifiable {
  var id: String { roll + "/" + student }
  let group, roll, student, state, receiver: String
  let revision: Int
  var payload: [String: Any] {
    [
      "op": "mark", "group": group, "roll": roll, "student": student, "state": state,
      "receiver": receiver, "revision": revision,
    ]
  }
}

@MainActor
final class CampusStore: ObservableObject {
  @Published private(set) var state: CampusState?
  @Published var pending: CampusDraft?
  @Published var observations: [CampusObservation] = []
  @Published var issue = ""
  @Published private(set) var online = false
  @Published private(set) var working = false
  @Published private(set) var personalQuiet = UserDefaults.standard.bool(
    forKey: "schoolPersonalQuiet")
  var activeIncident: Bool { state?.incidents?.contains(where: { $0.active }) == true }
  var autoQuiet: Bool { activeIncident && state?.role.id != "family" }
  var quiet: Bool { autoQuiet || personalQuiet }
  func setPersonalQuiet(_ enabled: Bool) {
    personalQuiet = enabled
    UserDefaults.standard.set(enabled, forKey: "schoolPersonalQuiet")
  }
  private var pairing: Pairing?
  private var network: URLSession?
  private var generation = UUID()
  private var session = UUID().uuidString
  private var refreshID: UUID?
  private var cacheName: String {
    "institution-"
      + SHA256.hash(data: Data((pairing?.token ?? "").utf8)).map { String(format: "%02x", $0) }
      .joined()
  }
  private struct Cache: Codable {
    let state: CampusState
    let pending: CampusDraft?
    let observations: [CampusObservation]
    let session: String
  }

  static func parse(_ link: String) throws -> Pairing {
    guard var u = URLComponents(string: link.trimmingCharacters(in: .whitespacesAndNewlines)),
      u.path == "/campus/"
    else {
      throw ClientError("Use an institution access link ending in /campus/ and its private key.")
    }
    u.path = "/"
    return try Pairing(u.string ?? "")
  }
  init() {
    if let link = Secrets.get("campus-access"), let p = try? Self.parse(link) {
      configure(p)
      if let stored = try? Storage.load(Cache.self, cacheName) {
        if stored.state.expires > Date().timeIntervalSince1970 {
          state = stored.state
          pending = stored.pending
          observations = stored.observations
          session = stored.session
        } else {
          if stored.state.role.id != "family"
            && stored.state.incidents?.contains(where: { $0.active }) == true
          {
            setPersonalQuiet(true)
          }
          disconnect()
        }
      }
    }
  }
  private func configure(_ p: Pairing) {
    pairing = p
    generation = UUID()
    let config = URLSessionConfiguration.ephemeral
    config.timeoutIntervalForRequest = 8
    config.httpShouldSetCookies = false
    network = URLSession(
      configuration: config, delegate: PinDelegate(pin: p.pin), delegateQueue: nil)
  }
  func connect(_ link: String) async {
    guard !working, state == nil else { return }
    working = true
    defer { working = false }
    do {
      configure(try Self.parse(link))
      let value = try await fetch(nil)
      if value.shared {
        throw ClientError(
          "Open this shared-device link in a dedicated browser. Each visitor gets a fresh session there."
        )
      }
      try Secrets.set("campus-access", link)
      try accept(value)
    } catch {
      disconnect()
      issue = error.localizedDescription
    }
  }
  func disconnect() {
    if autoQuiet { setPersonalQuiet(true) }
    network?.invalidateAndCancel()
    if pairing != nil { try? Storage.remove(cacheName) }
    try? Secrets.set("campus-access", nil)
    generation = UUID()
    refreshID = nil
    pairing = nil
    network = nil
    state = nil
    pending = nil
    observations = []
    session = UUID().uuidString
    online = false
    issue = ""
  }
  private func cache() throws {
    guard var safe = state else { return }
    safe.requests = []
    safe.queue = []
    try Storage.save(
      Cache(state: safe, pending: pending, observations: observations, session: session), cacheName)
  }
  private func fetch(_ payload: [String: Any]?, renewDuty: Bool = true) async throws -> CampusState
  {
    guard let p = pairing, let network else {
      throw ClientError("Connect to your institution first.")
    }
    let g = generation
    var req = URLRequest(url: p.base.appendingPathComponent("campus/api"))
    req.setValue("Bearer " + p.token, forHTTPHeaderField: "Authorization")
    req.setValue(
      renewDuty && state?.on_duty == true && online ? "1" : "0",
      forHTTPHeaderField: "X-Campus-On-Duty")
    let known = (state?.incidents ?? []).filter { $0.active }.prefix(64).map(\.id)
    req.setValue(known.joined(separator: ","), forHTTPHeaderField: "X-School-Active")
    req.setValue(session, forHTTPHeaderField: "X-Campus-Session")
    if let payload {
      req.httpMethod = "POST"
      req.setValue("application/json", forHTTPHeaderField: "Content-Type")
      req.httpBody = try JSONSerialization.data(withJSONObject: payload)
    }
    let (data, response) = try await network.data(for: req)
    guard g == generation else { throw CancellationError() }
    guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
      let status = (response as? HTTPURLResponse)?.statusCode
      if status == 401 {
        disconnect()
        throw ClientError("Institution access expired or was revoked.")
      }
      let msg =
        (try? JSONSerialization.jsonObject(with: data) as? [String: String])?["error"]
        ?? (String(data: data, encoding: .utf8) ?? "")
      throw ClientError(
        msg.isEmpty ? "No institution confirmation." : String(msg.prefix(500)), statusCode: status)
    }
    return try JSONDecoder().decode(CampusState.self, from: data)
  }
  private func accept(_ value: CampusState) throws {
    let previous = (state?.incidents ?? []).filter { $0.active }
    if previous.contains(where: { old in !(value.incidents ?? []).contains { $0.id == old.id } }) {
      online = false
      throw ClientError(
        "Last school instruction retained. An official all-clear is still outstanding.")
    }
    state = value
    online = true
    issue = ""
    if let d = pending,
      value.requests.contains(where: {
        $0.id.caseInsensitiveCompare(d.id.uuidString) == .orderedSame
      })
    {
      pending = nil
    }
    try cache()
  }
  private var visibleMonitors = 0
  func monitor(backgroundTab: Bool = false) async {
    if !backgroundTab { visibleMonitors += 1 }
    defer { if !backgroundTab { visibleMonitors -= 1 } }
    while !Task.isCancelled {
      if !backgroundTab || visibleMonitors == 0 { await refresh(renewDuty: !backgroundTab) }
      do { try await Task.sleep(for: .seconds(5)) } catch { return }
    }
  }

  func refresh(renewDuty: Bool = true) async {
    guard pairing != nil, !working, refreshID == nil else { return }
    if let state, state.expires <= Date().timeIntervalSince1970 {
      disconnect()
      issue = "Institution access expired."
      return
    }
    let id = UUID()
    refreshID = id
    defer { if refreshID == id { refreshID = nil } }
    do {
      let value = try await fetch(nil, renewDuty: renewDuty)
      if refreshID == id { try accept(value) }
    } catch {
      if refreshID == id {
        online = false
        issue = "No fresh response. Use the listed fallback phone contact."
      }
    }
  }
  @discardableResult
  func send(_ body: [String: Any]) async -> Bool {
    guard !working else { return false }
    refreshID = nil
    working = true
    defer { working = false }
    do {
      try accept(await fetch(body))
      return true
    } catch {
      if !(error is ClientError) { online = false }
      issue = error.localizedDescription
      return false
    }
  }
  func submit(_ draft: CampusDraft) async {
    guard pending == nil || pending?.id == draft.id else {
      issue = "Review your outstanding request first."
      return
    }
    do {
      pending = draft
      try cache()
    } catch {
      issue = error.localizedDescription
      return
    }
    await send(draft.payload)
  }
  func discardDraft() {
    pending = nil
    do { try cache() } catch { issue = error.localizedDescription }
  }
  func observe(_ observation: CampusObservation) async {
    observations.removeAll { $0.id == observation.id }
    observations.append(observation)
    do { try cache() } catch {
      issue = error.localizedDescription
      return
    }
    if online { await retry(observation) }
  }
  func retry(_ o: CampusObservation) async {
    if await send(o.payload) { discard(o) }
  }
  func discard(_ o: CampusObservation) {
    observations.removeAll { $0.id == o.id }
    do { try cache() } catch { issue = error.localizedDescription }
  }
}
