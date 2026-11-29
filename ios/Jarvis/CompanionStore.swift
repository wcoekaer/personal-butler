import CryptoKit
import Foundation
import UserNotifications

@MainActor
final class CompanionStore: ObservableObject {
  @Published var destination = ""
  @Published var backup = ""
  @Published var sharedBrief = ""
  @Published var reviewPlace: String?
  @Published var pingStatus = ""
  let tracker = TripTracker()
  let sensors = SafetySensors()
  @Published var snapshot: Snapshot?
  @Published var state = DeviceState()
  @Published var live = false
  @Published var channel = "Offline"
  @Published var error: String?
  @Published var notes: [Note] = []
  @Published var directChoice: DailyContact?
  @Published var reminder: Reminder?
  @Published var privateUpdated: Date?
  @Published var changed: [String] = []
  @Published var localReceipt = "Checking local reminder"
  @Published var pending = false
  @Published var pairedHost: String?
  @Published var hasMirror = false
  var pickupOwner: String? {
    base.map { SHA256.hash(data: Data($0.token.utf8)).map { String(format: "%02x", $0) }.joined() }
  }
  private var base: Pairing?
  private var mirror: RemoteMirror?
  private var client: URLSession?
  private var stream: Task<Void, Never>?
  private var socket: URLSessionWebSocketTask?
  private var visit: [String: [String]] = [:]
  private var generation = UUID()
  private var privateRevision = 0
  private var lastCache = Date.distantPast
  private(set) var schoolQuiet = false
  func setSchoolQuiet(_ value: Bool) {
    let changed = schoolQuiet != value
    schoolQuiet = value
    guard let plan = reminder else { return }
    if value {
      notifications.removePendingNotificationRequests(withIdentifiers: plan.notificationIDs)
      notifications.removeDeliveredNotifications(withIdentifiers: plan.notificationIDs)
      localReceipt = "Local cues paused for school emergency"
    } else if changed {
      Task {
        guard reminder?.id == plan.id else { return }
        do {
          try await schedule(plan, futureOnly: true)
          await updateLocalReceipt()
        } catch { self.error = error.localizedDescription }
      }
    }
  }
  private let notifications = UNUserNotificationCenter.current()

  init() {
    sensors.bind(self)
    do {
      if let data = try Storage.read("snapshot") { snapshot = try Snapshot(data) }
      notes = try Storage.load([Note].self, "notes") ?? []
      directChoice = try Storage.load(DailyContact.self, "daily-contact")
      reminder = try Storage.load(Reminder.self, "reminder")
      state = try Storage.load(DeviceState.self, "receipts") ?? DeviceState()
      privateUpdated = try Storage.load(Date.self, "receipt-date")
      expireNotes()
    } catch { self.error = error.localizedDescription }
    if let link = Secrets.get("pair"), let pair = try? Pairing(link) { configure(pair) }
    if let link = Secrets.get("mirror") {
      mirror = try? RemoteMirror(link)
      hasMirror = mirror != nil
    }
  }

  func expireNotes() {
    if let choice = directChoice, !choice.active(at: .now) {
      do { try setDailyContact(nil) } catch { self.error = error.localizedDescription }
    }
    let retained = notes.filter { ($0.expires ?? .distantFuture) > Date() }
    if retained != notes {
      do { try replaceNotes(retained) } catch { self.error = error.localizedDescription }
    }
  }

  func replaceNotes(_ updated: [Note]) throws {
    try Storage.save(updated, "notes")
    notes = updated
  }

  func setDailyContact(_ choice: DailyContact?) throws {
    if let choice {
      try Storage.save(choice, "daily-contact")
    } else {
      try Storage.remove("daily-contact")
    }
    directChoice = choice
  }

  func directNumber(at time: Date = .now) -> String {
    if let choice = directChoice, choice.active(at: time) { return choice.number }
    return Secrets.get("help-contact") ?? ""
  }

  private func configure(_ pair: Pairing) {
    client?.invalidateAndCancel()
    base = pair
    pairedHost = pair.base.host
    let config = URLSessionConfiguration.ephemeral
    config.timeoutIntervalForRequest = 7
    config.httpShouldSetCookies = false
    client = URLSession(
      configuration: config, delegate: PinDelegate(pin: pair.pin), delegateQueue: nil)
  }

  func pair(_ link: String) async throws {
    let pair = try Pairing(link)
    if let base, base.token != pair.token || base.pin != pair.pin {
      throw ClientError("Disconnect the current device before pairing another.")
    }
    configure(pair)
    do {
      let result = try await request("v1/state")
      let verified = try JSONDecoder().decode(DeviceState.self, from: result)
      try Secrets.set("pair", link)
      state = verified
      resume()
    } catch {
      if Secrets.get("pair") == nil {
        client?.invalidateAndCancel()
        client = nil
        base = nil
        pairedHost = nil
      }
      throw error
    }
  }

  func setMirror(_ link: String) throws {
    let value = link.isEmpty ? nil : try RemoteMirror(link)
    try Secrets.set("mirror", link.isEmpty ? nil : link)
    mirror = value
    hasMirror = value != nil
    resume()
  }

  func disconnect() throws {
    try sensors.reset()
    if var local = reminder {
      local.sensors = nil
      local.contact = nil
      local.sharing = nil
      local.sharingActive = false
      try persist(local)
    }
    tracker.stop()
    suspend()
    client?.invalidateAndCancel()
    try Secrets.set("pair", nil)
    try Secrets.set("mirror", nil)
    for name in ["snapshot", "receipts", "receipt-date"] { try Storage.remove(name) }
    client = nil
    base = nil
    pairedHost = nil
    mirror = nil
    hasMirror = false
    state = DeviceState()
    privateUpdated = nil
    snapshot = nil
    changed = []
  }

  private func request(_ path: String, _ payload: [String: Any]? = nil) async throws -> Data {
    guard let base, let client else {
      throw ClientError("Pair with your Mac in Connection settings.")
    }
    var r = URLRequest(url: base.base.appendingPathComponent(path))
    if ["v1/guard", "v1/research", "v1/route-weather"].contains(path) { r.timeoutInterval = 125 }
    r.setValue("Bearer " + base.token, forHTTPHeaderField: "Authorization")
    if let payload {
      r.httpMethod = "POST"
      r.httpBody = try JSONSerialization.data(withJSONObject: payload)
      r.setValue("application/json", forHTTPHeaderField: "Content-Type")
    }
    let (data, response) = try await client.data(for: r)
    guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
      let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: String])?["error"]
      throw ClientError(
        detail ?? "Jarvis declined the request. Check the device pairing.",
        statusCode: (response as? HTTPURLResponse)?.statusCode)
    }
    return data
  }

  func api<T: Decodable>(_ path: String, _ payload: [String: Any], as type: T.Type = T.self)
    async throws -> T
  {
    try JSONDecoder().decode(T.self, from: try await request(path, payload))
  }

  func resume() {
    if let imported = SharedPlace.consume() ?? (try? Storage.load(String.self, "incoming-place")) {
      destination = imported
      try? Storage.remove("incoming-place")
      NotificationCenter.default.post(name: .jarvisTripImported, object: nil)
    }
    if let reminder, reminder.sharing != nil { tracker.activate(reminder, store: self) }
    suspend()
    sensors.resume()
    expireNotes()
    visit = Dictionary(uniqueKeysWithValues: (snapshot?.cards ?? []).map { ($0.id, $0.rows) })
    let run = generation
    stream = Task { await monitor(run) }
  }

  func suspend() {
    sensors.pause()
    generation = UUID()
    stream?.cancel()
    stream = nil
    socket?.cancel(with: .goingAway, reason: nil)
    socket = nil
    live = false
    channel = "Offline"
  }

  private func accept(_ data: Data, from source: String) throws {
    let value = try Snapshot(data)
    if source == "Encrypted mirror", let snapshot, snapshot.generated > value.generated { return }
    changed = value.cards.filter { visit[$0.id] != nil && visit[$0.id] != $0.rows }.map(\.id)
    snapshot = value
    channel = source
    if Date().timeIntervalSince(lastCache) >= 15 {
      try Storage.write(data, "snapshot")
      lastCache = Date()
    }
  }

  private func monitor(_ run: UUID) async {
    while !Task.isCancelled && generation == run {
      do {
        if let base, let client {
          let first = try await request("status.json")
          try Task.checkCancellation()
          try accept(first, from: "Connected")
          try await refresh()
          var url = URLComponents(
            url: base.base.appendingPathComponent("ws"), resolvingAgainstBaseURL: false)!
          url.scheme = "wss"
          var r = URLRequest(url: url.url!)
          r.setValue("Bearer " + base.token, forHTTPHeaderField: "Authorization")
          let ws = client.webSocketTask(with: r)
          socket = ws
          ws.resume()
          defer { ws.cancel(with: .goingAway, reason: nil) }
          while !Task.isCancelled && generation == run {
            let message = try await ws.receive()
            try Task.checkCancellation()
            switch message {
            case .data(let data): try accept(data, from: "Live")
            case .string(let s): try accept(Data(s.utf8), from: "Live")
            @unknown default: continue
            }
            live = true
            if Date().timeIntervalSince(privateUpdated ?? .distantPast) > 8 { try await refresh() }
          }
        }
      } catch {
        guard generation == run && !Task.isCancelled else { return }
        channel = "Offline"
      }
      guard generation == run && !Task.isCancelled else { return }
      live = false
      if let mirror {
        do {
          let data = try await mirror.fetch()
          try Task.checkCancellation()
          try accept(data, from: "Encrypted mirror")
        } catch { if generation == run { channel = "Offline" } }
      }
      guard base != nil || mirror != nil else { return }
      try? await Task.sleep(for: .seconds(base == nil ? 30 : 8))
    }
  }

  private func apply(_ data: Data) throws {
    let result = try JSONDecoder().decode(DeviceState.self, from: data)
    privateRevision += 1
    state = result
    if var local = reminder, let plan = result.plans.first(where: { $0.id == local.key }),
      local.contact != plan.contact
    {
      local.contact = plan.contact
      try persist(local)
    }
    sensors.reconcile()
    privateUpdated = Date()
    try Storage.save(result, "receipts")
    try Storage.save(privateUpdated, "receipt-date")
  }

  func refresh() async throws {
    let run = generation
    let revision = privateRevision
    let data = try await request("v1/state")
    guard generation == run, !Task.isCancelled else { throw CancellationError() }
    if revision == privateRevision { try apply(data) }
    if state.portal_capable == true && state.read_only != true
      && reminder?.sensors?.isEmpty == false
    {
      _ = try? await request("v1/device-health", sensors.health)
    }
  }

  func command(_ name: String, _ fields: [String: Any]) async throws {
    try apply(
      await request("v1/command", ["id": UUID().uuidString, "action": name, "data": fields]))
  }

  func updateLocalReceipt() async {
    guard let plan = reminder else { return }
    if schoolQuiet {
      localReceipt = "Local cues paused for school emergency"
      return
    }
    let pending = await notifications.pendingNotificationRequests()
    let delivered = await notifications.deliveredNotifications()
    guard reminder?.id == plan.id else { return }
    if delivered.contains(where: { plan.notificationIDs.contains($0.request.identifier) }) {
      localReceipt = "Reminder posted on this iPhone"
    } else if pending.contains(where: { plan.notificationIDs.contains($0.identifier) }) {
      localReceipt = "Local reminder scheduled"
    } else if plan.due <= Date.now {
      localReceipt = "Deadline passed · notification receipt unavailable"
    } else {
      localReceipt = "Local reminder unconfirmed"
    }
  }

  private func schedule(_ plan: Reminder, futureOnly: Bool = false) async throws {
    guard !schoolQuiet else { return }
    guard try await notifications.requestAuthorization(options: [.alert, .sound]) else {
      throw ClientError("Allow notifications in iPhone Settings to schedule a check-in.")
    }
    notifications.removeDeliveredNotifications(withIdentifiers: plan.notificationIDs)
    for (index, offset) in [0, 300, 600].enumerated() {
      guard !schoolQuiet else { return }
      if futureOnly && plan.due.timeIntervalSinceNow + Double(offset) <= 0 { continue }
      let content = UNMutableNotificationContent()
      content.title = [PingStage.due.title, PingStage.overdue.title, PingStage.red.title][index]
      content.body = "Open Jarvis to finish or extend your check-in."
      content.threadIdentifier = plan.key
      content.sound = .default
      let trigger = UNTimeIntervalNotificationTrigger(
        timeInterval: max(1, plan.due.timeIntervalSinceNow + Double(offset)), repeats: false)
      try await notifications.add(
        UNNotificationRequest(
          identifier: plan.notificationIDs[index], content: content, trigger: trigger))
      if schoolQuiet {
        notifications.removePendingNotificationRequests(withIdentifiers: plan.notificationIDs)
        return
      }
    }
  }

  private func persist(_ plan: Reminder) throws {
    try Storage.save(plan, "reminder")
    reminder = plan
  }

  func start(
    minutes: Int, contact: String?, sharing: String? = nil, sensorTypes: [String] = [],
    sharePortal: Bool = false
  )
    async throws
  {
    guard reminder == nil else { throw ClientError("A check-in is already active.") }
    if !sensorTypes.isEmpty && (contact == nil || state.sensor_capable != true || !live) {
      throw ClientError("Choose a reachable Mac and a trusted contact for sensor alerts.")
    }
    var plan = Reminder(
      due: Date().addingTimeInterval(Double(minutes) * 60), contact: contact, backup: backup,
      place: destination, sharing: sharing)
    plan.sensors = sensorTypes.isEmpty ? nil : sensorTypes.sorted()
    do { try await schedule(plan) } catch {
      notifications.removePendingNotificationRequests(withIdentifiers: plan.notificationIDs)
      throw error
    }
    do { try persist(plan) } catch {
      notifications.removePendingNotificationRequests(withIdentifiers: plan.notificationIDs)
      throw error
    }
    localReceipt =
      schoolQuiet ? "Local cues paused for school emergency" : "Local reminder scheduled"
    if let contact {
      // Keep the ID until reconciled, including when a response is lost after acceptance.
      var payload: [String: Any] = [
        "action": "start", "id": plan.key, "due": plan.due.timeIntervalSince1970,
        "contact": contact, "authorized": true, "red_after": 600,
      ]
      if !sensorTypes.isEmpty { payload["sensors"] = sensorTypes }
      try apply(await request("v1/check-in", payload))
      if !sensorTypes.isEmpty
        && state.plans.first(where: { $0.id == plan.key })?.sensors?.sorted()
          != sensorTypes.sorted()
      {
        throw ClientError("Mac did not confirm sensor monitoring. Your timer remains active.")
      }

    }
    if let sharing {
      let _: PingReply = try await api(
        "v1/position",
        [
          "action": "start", "consent": true, "id": plan.key, "place": destination,
          "expires": plan.sharingEnd.timeIntervalSince1970, "mode": sharing, "portal": sharePortal,
        ])
      plan.sharingActive = true
      try persist(plan)
      tracker.activate(plan, store: self)
      pingStatus = "Sharing authorized · awaiting location"
    }
  }

  func disableSharing() async throws {
    guard var plan = reminder else { return }
    tracker.stop()
    plan.sharing = nil
    try persist(plan)
    pingStatus = "Collection stopped on this phone"
    let _: PingReply = try await api("v1/position", ["action": "stop", "id": plan.key])
    pingStatus = "Last location removed from Jarvis"
  }

  func change(_ action: String) async throws {
    guard var plan = reminder else { return }
    let modify = action == "extend" || action == "shorten"
    let due =
      action == "shorten"
      ? Date().addingTimeInterval(120) : max(Date(), plan.due).addingTimeInterval(15 * 60)
    if plan.contact != nil {
      // A successful fresh state proves whether Jarvis owns this ID.
      try await refresh()
      if let server = state.plans.first(where: { $0.id == plan.key }),
        ["armed", "muted"].contains(server.status)
      {
        try apply(
          await request(
            "v1/check-in",
            [
              "action": modify ? "extend" : action, "id": plan.key,
              "due": due.timeIntervalSince1970,
            ]))
      } else if modify {
        throw ClientError(
          "Jarvis has no active deadline for this check-in. Finish it and start a new one.")
      }
    }
    if modify {
      if let remote = state.plans.first(where: { $0.id == plan.key }) {
        plan.contact = remote.contact
      }
      plan.due = due
      try persist(plan)
      sensors.reconcile()
      try await schedule(plan)
      if plan.sharing != nil {
        let _: PingReply = try await api(
          "v1/position",
          ["action": "deadline", "id": plan.key, "expires": plan.sharingEnd.timeIntervalSince1970])
        tracker.activate(plan, store: self)
      }
    } else {
      tracker.stop()
      if plan.sharing != nil {
        do {
          let _: PingReply = try await api("v1/position", ["action": "stop", "id": plan.key])
        } catch {
          self.error =
            "Collection stopped. The Mac could not confirm deletion; its last fix expires at "
            + plan.sharingEnd.formatted()
        }
      }
      try Storage.remove("reminder")
      notifications.removePendingNotificationRequests(withIdentifiers: plan.notificationIDs)
      notifications.removeDeliveredNotifications(withIdentifiers: plan.notificationIDs)
      reminder = nil
      sensors.reconcile()
      if action == "finish" {
        reviewPlace = plan.place ?? ""
        backup = ""
      }
    }
  }

  func cancelServer(_ plan: Plan) async throws {
    try apply(await request("v1/check-in", ["action": "cancel", "id": plan.id]))
  }

  func changeRecipient(_ plan: Plan, to name: String) async throws {
    try apply(
      await request(
        "v1/check-in",
        [
          "action": "recipient", "id": plan.id, "contact": name, "authorized": true,
          "revision": plan.recipient_revision ?? 0,
        ]))
  }

  func confirm(_ plan: Plan, code: String) async throws {
    try apply(await request("v1/check-in", ["action": "confirm", "id": plan.id, "code": code]))
  }

  func perform(_ work: @escaping () async throws -> Void) {
    guard !pending else { return }
    pending = true
    Task {
      defer { pending = false }
      do { try await work() } catch { self.error = error.localizedDescription }
    }
  }
}
