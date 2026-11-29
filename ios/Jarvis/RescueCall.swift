import AVFAudio
import SwiftUI
import UserNotifications

@MainActor
final class RescueSession: ObservableObject {
  enum Stage { case idle, waiting, ringing, conversation }
  struct Cue: Codable {
    let id: UUID
    let due: Date
    let video: Bool
  }
  @Published private(set) var stage = Stage.idle
  @Published private(set) var cue: Cue?
  @Published private(set) var line = 0
  @Published private(set) var error = ""
  @Published private(set) var scheduling = false
  nonisolated static let notificationID = "jarvis.rescue.cue"
  static let script = [
    "Hey, have you got a minute?", "Great. Could you step somewhere you can talk?",
    "Take your time. I wanted to go over our plans.", "Would later this evening work for you?",
    "That works for me. We can pick this up later. Talk soon.",
  ]
  private let speech = AVSpeechSynthesizer()
  private var tone: AVAudioPlayer?
  private var task: Task<Void, Never>?
  private var active = false
  private var quiet = false
  func setQuiet(_ enabled: Bool) {
    quiet = enabled
    if enabled { end() }
  }
  init() {
    cue = try? Storage.load(Cue.self, "rescue-cue")
    if cue != nil { stage = .waiting }
  }
  func schedule(delay: Int, video: Bool) async {
    guard !quiet else {
      error = "Rescue cues are paused during school quiet mode."
      return
    }
    guard stage == .idle, !scheduling else { return }
    scheduling = true
    defer { scheduling = false }
    error = ""
    let pending = Cue(id: UUID(), due: Date().addingTimeInterval(Double(delay)), video: video)
    do {
      if delay > 0 {
        let center = UNUserNotificationCenter.current()
        guard try await center.requestAuthorization(options: [.alert, .sound]) else {
          throw ClientError(
            "Notifications are off. Choose Ring now, or allow notifications in Settings.")
        }
        let content = UNMutableNotificationContent()
        content.title = "Call reminder"
        content.body = "Tap to open."
        content.sound = UNNotificationSound(named: UNNotificationSoundName("RescueTone.wav"))
        try Storage.save(pending, "rescue-cue")
        let request = UNNotificationRequest(
          identifier: Self.notificationID, content: content,
          trigger: UNTimeIntervalNotificationTrigger(
            timeInterval: max(1, pending.due.timeIntervalSinceNow), repeats: false))
        try await center.add(request)
      }
      guard !quiet else {
        end()
        return
      }
      cue = pending
      stage = .waiting
      if active { resume() }
    } catch {
      try? Storage.remove("rescue-cue")
      self.error = error.localizedDescription
    }
  }
  func resume() {
    active = true
    guard let cue, stage == .waiting else { return }
    task?.cancel()
    let delay = cue.due.timeIntervalSinceNow
    if delay < -120 {
      end()
      return
    }
    if delay <= 0 {
      ring()
      return
    }
    task = Task {
      do { try await Task.sleep(for: .seconds(delay)) } catch { return }
      if active && self.cue?.id == cue.id { ring() }
    }
  }
  func background() {
    active = false
    task?.cancel()
    if stage == .conversation || stage == .ringing { end() }
  }
  func inactive() {
    active = false
    if stage == .waiting { task?.cancel() }
  }
  private func clearNotification() {
    let center = UNUserNotificationCenter.current()
    center.removePendingNotificationRequests(withIdentifiers: [Self.notificationID])
    center.removeDeliveredNotifications(withIdentifiers: [Self.notificationID])
  }
  private func ring() {
    guard !quiet, stage == .waiting else { return }
    clearNotification()
    try? Storage.remove("rescue-cue")
    stage = .ringing
    if let url = Bundle.main.url(forResource: "RescueTone", withExtension: "wav") {
      try? AVAudioSession.sharedInstance().setCategory(.ambient)
      tone = try? AVAudioPlayer(contentsOf: url)
      tone?.numberOfLoops = 5
      tone?.play()
    }
    UINotificationFeedbackGenerator().notificationOccurred(.warning)
    task = Task {
      do { try await Task.sleep(for: .seconds(30)) } catch { return }
      if stage == .ringing { end() }
    }
  }
  func answer() {
    guard stage == .ringing else { return }
    task?.cancel()
    tone?.stop()
    stage = .conversation
    line = 0
    playLine()
  }
  private func playLine() {
    speech.stopSpeaking(at: .immediate)
    let utterance = AVSpeechUtterance(string: Self.script[line])
    utterance.voice = AVSpeechSynthesisVoice(language: "en-US")
    utterance.rate = 0.46
    speech.speak(utterance)
    task = Task {
      do { try await Task.sleep(for: .seconds(9)) } catch { return }
      advance()
    }
  }
  func advance() {
    guard stage == .conversation else { return }
    task?.cancel()
    if line + 1 == Self.script.count {
      end()
      return
    }
    line += 1
    playLine()
  }
  func end() {
    task?.cancel()
    task = nil
    tone?.stop()
    tone = nil
    speech.stopSpeaking(at: .immediate)
    clearNotification()
    try? Storage.remove("rescue-cue")
    cue = nil
    stage = .idle
  }
}

struct RescueCallView: View {
  @EnvironmentObject var store: CompanionStore
  @EnvironmentObject var session: RescueSession
  @Environment(\.openURL) var openURL
  @State private var delay = 0
  @State private var video = false
  @State private var handoff: Handoff?
  struct Handoff: Identifiable {
    var id: String { scheme }
    let scheme, number: String
  }
  var body: some View {
    Form {
      ConsolePanel(
        label: "Help me leave", title: "Rescue call",
        detail: "An opening to say “I need to take this.”", symbol: "phone.arrow.down.left"
      ).panelRow()
      Section {
        Picker("Call style", selection: $video) {
          Text("Voice").tag(false)
          Text("Virtual host").tag(true)
        }.pickerStyle(.segmented)
        Picker("When to ring", selection: $delay) {
          Text("Now").tag(0)
          ForEach([10, 30, 60], id: \.self) { Text("In \($0) seconds").tag($0) }
        }
        .accessibilityIdentifier("rescueDelay")
        if session.stage == .waiting, let cue = session.cue {
          LabeledContent("Scheduled", value: cue.due.formatted(date: .omitted, time: .standard))
          Button("Cancel scheduled cue") { session.end() }
        } else {
          Button(delay == 0 ? "Ring now" : "Schedule call cue") {
            Task { await session.schedule(delay: delay, video: video) }
          }.disabled(session.scheduling)
        }
        if !session.error.isEmpty { Text(session.error).font(.footnote) }
      } header: {
        Text("Private call cue")
      } footer: {
        Text(
          "Plays a scripted voice on this iPhone. The virtual host is animated. Nobody hears or sees you. A delayed cue uses a notification when locked. Focus and sound settings apply."
        )
      }
      Section {
        NavigationLink("Choose a safe contact today") { ContactChoiceView() }
        TimelineView(.periodic(from: .now, by: 1)) { tick in
          let number = store.directNumber(at: tick.date)
          LabeledContent("To", value: DailyContact.label(number))
          Button("Call a real person") { handoff = Handoff(scheme: "tel", number: number) }
            .disabled(number.isEmpty)
          Button("Start a FaceTime video call") {
            handoff = Handoff(scheme: "facetime", number: number)
          }.disabled(number.isEmpty)
        }
      } header: {
        Text("Have someone with you")
      } footer: {
        Text(
          "Phone or FaceTime shows whether the person answers. FaceTime controls what your camera shares."
        )
      }
    }.missionList().navigationTitle("Rescue call").navigationBarTitleDisplayMode(.inline)
      .alert(
        "Place a real call?",
        isPresented: Binding(get: { handoff != nil }, set: { if !$0 { handoff = nil } }),
        presenting: handoff
      ) { item in
        Button("Call " + DailyContact.label(item.number)) {
          guard item.number == store.directNumber(),
            let number = DailyContact.normalized(item.number),
            let url = URL(string: item.scheme + ":" + number)
          else { return }
          session.end()
          openURL(url) { if !$0 { store.error = "This device could not open the call." } }
        }
        Button("Cancel", role: .cancel) {}
      } message: { item in
        Text(
          item.scheme == "facetime"
            ? "Open FaceTime to reach this number by video." : "Open Phone to call this number.")
      }
  }
}

struct RescueConversation: View {
  @EnvironmentObject var session: RescueSession
  @Environment(\.accessibilityReduceMotion) var reduceMotion
  var body: some View {
    ZStack {
      LinearGradient(
        colors: [.canvas, .surface, .black], startPoint: .topLeading, endPoint: .bottomTrailing
      ).ignoresSafeArea()
      VStack(spacing: 24) {
        Spacer()
        let answered = session.stage == .conversation
        if answered && session.cue?.video == true {
          TimelineView(.animation(minimumInterval: 0.12, paused: reduceMotion)) { frame in
            let t = reduceMotion ? 0 : frame.date.timeIntervalSinceReferenceDate
            Canvas { context, size in
              let scale = min(size.width / 240, size.height / 220)
              context.translateBy(x: (size.width - 240 * scale) / 2, y: 0)
              context.scaleBy(x: scale, y: scale)
              func oval(_ x: Double, _ y: Double, _ w: Double, _ h: Double, _ color: Color) {
                context.fill(
                  Path(ellipseIn: CGRect(x: x, y: y, width: w, height: h)), with: .color(color))
              }
              oval(23, 12, 194, 194, .teal.opacity(0.18))
              oval(47, 158, 146, 88, .teal)
              oval(103, 129, 34, 47, Color(red: 0.66, green: 0.43, blue: 0.33))
              oval(72, 37, 96, 122, Color(red: 0.78, green: 0.55, blue: 0.43))
              oval(71, 24, 97, 45, .indigo)
              let blink = t.truncatingRemainder(dividingBy: 4) < 0.18 && !reduceMotion
              for x in [96.0, 137.0] { oval(x, 90, 7, blink ? 2 : 7, .black) }
              oval(110, 122, 20, 4 + abs(sin(t * 3)) * 4, .brown)
            }
          }.frame(height: 220).accessibilityLabel("Animated virtual host")
        } else {
          Image(systemName: answered ? "waveform.circle.fill" : "phone.circle.fill").font(
            .system(size: 84)
          ).foregroundStyle(.lagoon)
        }
        Text(answered ? "Call companion" : "Incoming call cue").font(.largeTitle.bold())
        Text("Private simulation · no live connection").font(.subheadline).foregroundStyle(
          .secondary)
        if answered {
          Text(RescueSession.script[session.line]).font(.title3).multilineTextAlignment(.center)
          Button("Next line") { session.advance() }
        }
        Spacer()
        if !answered {
          Button("Answer cue") { session.answer() }.buttonStyle(.borderedProminent).tint(.teal)
        }
        Button(answered ? "End call cue" : "Decline cue", role: .destructive) { session.end() }
          .buttonStyle(.bordered)
      }.padding(28)
    }
  }
}
