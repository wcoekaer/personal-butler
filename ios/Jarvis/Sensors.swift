import AVFoundation
import CoreMotion
import SoundAnalysis
import SwiftUI
import UserNotifications

struct ImpactFilter {
  private var lowStart: Double?, dropAt: Double?, previous: Double?
  mutating func sample(x: Double, y: Double, z: Double, time: Double) -> (String, Double)? {
    let g = sqrt(x * x + y * y + z * z)
    guard g.isFinite, time.isFinite else { return nil }
    if let prev = previous, time < prev || time - prev > 0.25 {
      lowStart = nil
      dropAt = nil
    }
    previous = time
    if g < 0.45 {
      if lowStart == nil { lowStart = time }
      if let lowStart, time - lowStart >= 0.055 { dropAt = time }
      return nil
    }
    lowStart = nil
    let dropped = dropAt.map { time - $0 <= 0.9 } ?? false
    guard g >= 3.5 || (dropped && g >= 2) else { return nil }
    dropAt = nil
    return (dropped ? "drop" : "impact", g)
  }
}

enum SensorKind {
  static func sound(_ identifier: String) -> String? {
    switch identifier.replacingOccurrences(of: " ", with: "_") {
    case "glass_breaking": return "glass"
    case "gunshot_gunfire": return "bang"
    case "screaming", "yell", "shout", "children_shouting": return "voice"
    default: return nil
    }
  }
  static func title(_ kind: String) -> String {
    switch kind {
    case "impact": return "Strong phone impact"
    case "drop": return "Drop-like phone impact"
    case "glass": return "Possible glass breaking"
    case "bang": return "Possible gunfire-like sound"
    case "voice": return "Possible screaming or yelling"
    case "visual": return "Reported visual concern"
    default: return "Reported sound concern"
    }
  }
}
struct SensorReceipt: Codable, Identifiable {
  let id, plan, kind, label, contact, status: String
  let observed, received, due, updated: Double
  let peak: Double?
  var description: String {
    switch status {
    case "waiting": return "Mac received · awaiting response"
    case "submitted": return "SMS provider accepted"
    case "unknown": return "SMS outcome unknown"
    case "failed": return "SMS submission failed"
    case "sending": return "Submitting SMS"
    case "expired": return "Expired before submission"
    case "cancelled": return "Contact alert cancelled"
    default: return status
    }
  }
}
struct SensorAck: Decodable {
  let id, status: String
  let due: Double
}
struct SensorDraft: Codable, Identifiable {
  var id = UUID().uuidString.lowercased()
  let plan, kind: String, observed: Double, peak: Double?
  var action = "detect"
  var revision: Int?
  var body: [String: Any] {
    var out: [String: Any] = [
      "id": id, "plan": plan, "action": action, "kind": kind, "observed": observed,
    ]
    if let peak { out["peak"] = peak }
    if let revision { out["revision"] = revision }
    return out
  }
}
private final class LiveSoundObserver: NSObject, SNResultsObserving {
  let detected: (String) -> Void
  let failed: () -> Void
  init(detected: @escaping (String) -> Void, failed: @escaping () -> Void) {
    self.detected = detected
    self.failed = failed
  }
  func request(_ request: SNRequest, didProduce result: SNResult) {
    guard let result = result as? SNClassificationResult,
      let best = result.classifications.first, best.confidence >= 0.75,
      let kind = SensorKind.sound(best.identifier)
    else { return }
    detected(kind)
  }
  func request(_ request: SNRequest, didFailWithError error: Error) { failed() }
}

// Core Audio invokes this tap on its audio thread. Keep it outside the UI actor.
private func connectAudioStream(
  _ node: AVAudioInputNode, format: AVAudioFormat, analysis: SNAudioStreamAnalyzer
) {
  node.installTap(onBus: 0, bufferSize: 4096, format: format) { buffer, when in
    analysis.analyze(buffer, atAudioFramePosition: when.sampleTime)
  }
}

@MainActor
final class SafetySensors: ObservableObject {
  @Published var motionStatus = "Off"
  @Published var soundStatus = "Off"
  @Published var delivery = ""
  @Published private(set) var drafts: [SensorDraft] = []
  @Published var prompt: SensorDraft?
  private let manager = CMMotionManager()
  private var filter = ImpactFilter()
  private weak var store: CompanionStore?
  private var plan: String?, expires = Date.distantPast, types: [String] = []
  private var last: [String: Date] = [:]
  private var engine: AVAudioEngine?, analyzer: SNAudioStreamAnalyzer?, observer: LiveSoundObserver?
  private var audioToken = UUID()
  private var micBusy = false
  private var uploader: Task<Void, Never>?
  private var generation = UUID()
  private var clock: Task<Void, Never>?
  private var foreground = false
  private var interruptions: NSObjectProtocol?
  init() { drafts = (try? Storage.load([SensorDraft].self, "sensor-outbox")) ?? [] }

  func bind(_ store: CompanionStore) { self.store = store }
  func resume() {
    foreground = true
    reconcile()
    flush()
  }
  func pause() {
    foreground = false
    stopMonitoring()
  }
  private func stopMonitoring() {
    manager.stopAccelerometerUpdates()
    filter = ImpactFilter()
    stopSound()
    motionStatus = "Paused"
    soundStatus = "Paused"
    plan = nil
    types = []
    clock?.cancel()
    clock = nil
  }
  func reset() throws {
    pause()
    generation = UUID()
    uploader?.cancel()
    uploader = nil
    drafts = []
    prompt = nil
    delivery = ""
    last = [:]
    try Storage.remove("sensor-outbox")
  }
  func reconcile() {
    guard foreground, let r = store?.reminder, r.sharingEnd > Date(),
      let server = store?.state.plans.first(where: { $0.id == r.key && $0.status == "armed" }),
      let authorized = server.sensors, !authorized.isEmpty, r.sensors == authorized.sorted()
    else {
      if plan != nil { stopMonitoring() }
      return
    }
    if plan == r.key && expires == r.sharingEnd && types == authorized { return }
    stopMonitoring()
    plan = r.key
    expires = r.sharingEnd
    types = authorized
    if types.contains("motion") {
      motionStatus = manager.isAccelerometerAvailable ? "Starting" : "Accelerometer unavailable"
      if manager.isAccelerometerAvailable {
        manager.accelerometerUpdateInterval = 1 / 50
        let activePlan = r.key
        manager.startAccelerometerUpdates(to: .main) { [weak self] data, error in
          MainActor.assumeIsolated {
            guard let self, self.plan == activePlan else { return }
            if error != nil {
              self.motionStatus = "Motion unavailable"
              return
            }
            guard let data else { return }
            if self.motionStatus != "Receiving samples" { self.motionStatus = "Receiving samples" }
            let a = data.acceleration
            if let (kind, peak) = self.filter.sample(x: a.x, y: a.y, z: a.z, time: data.timestamp) {
              self.detect(kind, peak: peak)
            }
          }
        }
      }
    } else {
      motionStatus = "Off"
    }
    if types.contains("sound") { startSound() } else { soundStatus = "Off" }
    clock = Task { [weak self] in
      try? await Task.sleep(for: .seconds(max(0, r.sharingEnd.timeIntervalSinceNow)))
      if !Task.isCancelled { self?.reconcile() }
    }
  }

  var health: [String: String] {
    func level(_ s: String) -> String {
      switch s {
      case "Receiving samples", "Listening on this iPhone": return "receiving"
      case "Off": return "off"
      case "Starting", "Starting microphone": return "starting"
      default: return s.hasPrefix("Paused") ? "paused" : "unavailable"
      }
    }
    return ["motion": level(motionStatus), "sound": level(soundStatus)]
  }

  func setMicBusy(_ value: Bool) {
    micBusy = value
    guard foreground, plan != nil, types.contains("sound") else { return }
    if value {
      stopSound()
      soundStatus = "Paused for Guard audio"
    } else {
      startSound()
    }
  }
  private func stopSound() {
    audioToken = UUID()
    if let engine {
      engine.stop()
      engine.inputNode.removeTap(onBus: 0)
      try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }
    engine = nil
    analyzer = nil
    observer = nil
  }
  private func startSound() {
    guard !micBusy, engine == nil, foreground else { return }
    let token = UUID()
    audioToken = token
    soundStatus = "Starting microphone"
    Task {
      guard await AVAudioApplication.requestRecordPermission() else {
        if token == audioToken { soundStatus = "Microphone permission denied" }
        return
      }
      guard token == audioToken, foreground else { return }
      do {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker])
        try session.setActive(true)
        let e = AVAudioEngine()
        let node = e.inputNode
        let format = node.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
          throw ClientError("No microphone input")
        }
        let analysis = SNAudioStreamAnalyzer(format: format)
        let o = LiveSoundObserver(
          detected: { [weak self] kind in
            Task { @MainActor in if self?.audioToken == token { self?.detect(kind) } }
          },
          failed: { [weak self] in
            Task { @MainActor in
              if self?.audioToken == token {
                self?.stopSound()
                self?.soundStatus = "Sound analysis interrupted"
              }
            }
          })
        try analysis.add(SNClassifySoundRequest(classifierIdentifier: .version1), withObserver: o)
        connectAudioStream(node, format: format, analysis: analysis)
        engine = e
        analyzer = analysis
        observer = o
        try e.start()
        soundStatus = "Listening on this iPhone"
      } catch {
        stopSound()
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        soundStatus = "Sound unavailable · " + error.localizedDescription
      }
    }
  }
  func detect(_ kind: String, peak: Double? = nil) {
    guard foreground, let plan, Date() < expires else { return }
    let group =
      ["impact", "drop"].contains(kind)
      ? "motion" : ["other_sound", "visual"].contains(kind) ? "manual" : "sound"
    guard types.contains(group) else { return }
    let key = plan + (group == "motion" ? "motion" : kind)
    guard last[key].map({ Date().timeIntervalSince($0) >= 60 }) ?? true else { return }
    last[key] = Date()
    let d = SensorDraft(
      plan: plan, kind: kind, observed: Date().timeIntervalSince1970, peak: peak,
      revision: store?.state.plans.first(where: { $0.id == plan })?.recipient_revision)
    drafts.append(d)
    save()
    prompt = d
    delivery = "Waiting for Mac receipt"
    if store?.schoolQuiet == true { flush(); return }
    UINotificationFeedbackGenerator().notificationOccurred(.warning)
    let content = UNMutableNotificationContent()
    content.title = "Jarvis safety check"
    content.body = "Open Jarvis to review the detected event."
    content.sound = .default
    UNUserNotificationCenter.current().add(
      .init(identifier: "sensor." + d.id, content: content, trigger: nil))
    flush()
  }
  func decide(_ item: SensorDraft, _ action: String) {
    if let i = drafts.firstIndex(where: { $0.id == item.id }) {
      drafts[i].action = action
    } else {
      var changed = item
      changed.action = action
      drafts.append(changed)
    }
    save()
    prompt = nil
    delivery = "Waiting for Mac confirmation"
    flush()
  }
  func fromReceipt(_ r: SensorReceipt) -> SensorDraft {
    SensorDraft(id: r.id, plan: r.plan, kind: r.kind, observed: r.observed, peak: r.peak)
  }
  private func save() {
    do { try Storage.save(drafts, "sensor-outbox") } catch {
      delivery = "Could not save alert for retry"
    }
  }
  func flush() {
    guard uploader == nil, !drafts.isEmpty, foreground, let store, store.pairedHost != nil else {
      return
    }
    let run = generation
    uploader = Task { [weak self] in
      guard let self else { return }
      defer { if generation == run { uploader = nil } }
      while foreground, generation == run, !Task.isCancelled, let item = drafts.first {
        let age = Date().timeIntervalSince1970 - item.observed
        if age > (item.action == "detect" ? 120 : 600) {
          drafts.removeFirst()
          save()
          delivery = "No Mac confirmation · check server receipts"
          if prompt?.id == item.id { prompt = nil }
          continue
        }
        do {
          let ack: SensorAck = try await store.api("v1/sensor-alert", item.body)
          guard generation == run else { return }
          if let i = drafts.firstIndex(where: { $0.id == item.id && $0.action == item.action }) {
            drafts.remove(at: i)
          }
          save()
          delivery =
            ack.status == "waiting"
            ? "Mac received · contact deadline "
              + ack.due.instant.formatted(date: .omitted, time: .standard)
            : "Mac receipt · " + ack.status
          if ack.status != "waiting" && prompt?.id == item.id { prompt = nil }
          try? await store.refresh()
        } catch {
          if generation != run { return }
          if let rejection = error as? ClientError, let code = rejection.statusCode,
            [400, 401, 403, 404].contains(code)
          {
            if let i = drafts.firstIndex(where: { $0.id == item.id && $0.action == item.action }) {
              drafts.remove(at: i)
              save()
            }
            delivery = "Mac declined this alert · " + rejection.message
            if prompt?.id == item.id { prompt = nil }
            continue
          }
          delivery = "Mac receipt unconfirmed · retrying"
          try? await Task.sleep(for: .seconds(3))
        }
      }
    }
  }
}

struct SensorStatusView: View {
  @EnvironmentObject var store: CompanionStore
  @ObservedObject var sensors: SafetySensors
  var body: some View {
    if let modes = store.reminder?.sensors, !modes.isEmpty {
      Section("Safety sensors · foreground only") {
        if modes.contains("motion") { LabeledContent("Motion", value: sensors.motionStatus) }
        if modes.contains("sound") { LabeledContent("Microphone", value: sensors.soundStatus) }
        if !sensors.delivery.isEmpty { Text(sensors.delivery).font(.footnote) }
        Text(
          "An impact measures the phone. A sound label is uncertain. Open Guard to report another observation."
        ).font(.footnote)
      }
    }
    if let receipts = store.state.sensor_alerts, !receipts.isEmpty {
      Section("Sensor alert receipts") {
        ForEach(receipts) { r in
          VStack(alignment: .leading, spacing: 4) {
            Text(r.label + (r.peak.map { String(format: " · %.1f g", $0) } ?? "")).bold()
            Text(r.description + " · " + r.contact).font(.subheadline)
            Text("Mac received " + r.received.instant.formatted()).font(.caption)
            if r.status == "waiting" {
              HStack {
                Button("I’m OK · cancel text") { sensors.decide(sensors.fromReceipt(r), "cancel") }
                Button("Notify now") { sensors.decide(sensors.fromReceipt(r), "notify") }
              }.buttonStyle(.borderless)
            }
          }
        }
      }
    }
  }
}
struct SensorPrompt: View {
  @ObservedObject var sensors: SafetySensors
  @EnvironmentObject var store: CompanionStore
  var body: some View {
    if let d = sensors.prompt {
      let r = store.state.sensor_alerts?.first { $0.id == d.id }
      VStack(alignment: .leading, spacing: 8) {
        Label(SensorKind.title(d.kind), systemImage: "waveform.path.ecg").font(.headline)
        Text(r?.description ?? sensors.delivery).font(.subheadline)
        if r == nil || r?.status == "waiting" {
          Text(
            "Are you OK? The Mac texts your chosen contact 30 seconds after it receives the event."
          ).font(.footnote)
          HStack {
            Button("I’m OK · cancel text") { sensors.decide(d, "cancel") }
            Spacer()
            Button("Notify now") { sensors.decide(d, "notify") }
          }.buttonStyle(.bordered)
        } else {
          Button("Dismiss") { sensors.prompt = nil }
        }
      }.tint(.lagoon).padding().background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16))
        .padding(
          .horizontal
        ).accessibilityElement(children: .contain)
    }
  }
}

struct ImmediateHelpView: View {
  @Environment(\.dismiss) var dismiss
  @EnvironmentObject var store: CompanionStore
  let onAsk: () -> Void
  @State private var focus = ""
  var body: some View {
    List {
      Section {
        Text("You can act on feeling uneasy. What would help right now?").font(.headline)
        NavigationLink("I want to leave") { LeaveView() }
        NavigationLink("Rescue call") { RescueCallView() }
        Button("Someone ignored my no") { focus = "boundary" }
        Button("They can see my phone") { focus = "privacy" }
      }
      if !focus.isEmpty {
        Section("Your options") {
          Text(
            focus == "boundary"
              ? "You already gave an answer. If it feels safe, end the conversation or go to someone you choose. You do not owe another explanation."
              : "You can close this screen. When it is safe, choose a private way to reach someone you trust."
          )
        }
      }
      Section {
        NavigationLink("Call someone or get emergency help") { HelpView() }
        Button("Ask Jarvis a follow-up", action: onAsk)
      }
    }.missionList().navigationTitle("Something feels wrong").navigationBarTitleDisplayMode(.inline)
      .toolbar { Button("Close") { dismiss() } }
  }
}
