import PhotosUI
import SwiftUI

struct GuardView: View {
  @EnvironmentObject var store: CompanionStore
  @EnvironmentObject private var awareness: AwarenessStore
  @State private var resumedArrival: String?
  @State private var reviewingPickup: AwarenessVisit?
  @State private var changeVisit: AwarenessVisit?
  @State private var changedQuestion = ""
  @State private var oneStep = false
  @EnvironmentObject var campus: CampusStore
  @State private var schoolHelp = false
  @StateObject private var audio = GuardAudio()
  @State private var question = ""
  @State private var photo: Data?
  @State private var selection: PhotosPickerItem?
  @State private var camera = false
  @State private var fullGuard = false
  @State private var working = false
  @State private var shareTrip = false
  @State private var conversation: [Turn] = []
  @State private var showingHelp = false
  @State private var quickHelp = false
  struct Turn: Identifiable {
    let id = UUID()
    let user, answer: String
    let live: Bool
  }
  var body: some View {
    if awareness.state.attention.style == "one_step" && !fullGuard {
      OneStepView().safeAreaInset(edge: .bottom) {
        HStack {
          NavigationLink("My attention") { AttentionView() }
          Spacer()
          Button("Show full Guard") { fullGuard = true }
        }
        .padding().background(Color.surface)
      }
    } else {
      conversationView
    }
  }
  private var conversationView: some View {
    List {
      ConsolePanel(
        label: "Personal guard", title: "Talk to me", detail: "Tell me what you see or hear.",
        symbol: "waveform"
      ).panelRow()
      Button("School emergency help") { schoolHelp = true }
      Button("I feel overwhelmed") {
        audio.speaker.stopSpeaking(at: .immediate)
        oneStep = true
      }
      NavigationLink {
        LeaveView()
      } label: {
        Label("Help me leave", systemImage: "door.left.hand.open")
      }
      NavigationLink {
        RescueCallView()
      } label: {
        Label("Rescue call", systemImage: "phone.arrow.down.left")
      }
      if awareness.state.attention.style == "one_step" {
        Button("Show one step at a time") { oneStep = true }
      }
      Section("Ask Jarvis") {
        TextField("What are you noticing?", text: $question, axis: .vertical).lineLimit(2...5)
        if SchoolHelp.matches(
          question, school: SchoolHelp.roles.contains(campus.state?.role.id ?? ""))
        {
          Text(campus.state?.role.id == "elementary" ? SchoolHelp.child : SchoolHelp.guidance)
          CampusCall(
            number: "911", title: "Call 911 (United States)",
            drill: campus.state?.site.drill == true)
          Button("Read school emergency instructions") {
            audio.stop()
            schoolHelp = true
          }
        }
        HStack {
          if audio.working {
            Button("Stop listening") { audio.stop() }
          } else {
            Button {
              Task {
                store.sensors.setMicBusy(true)
                await audio.dictate()
                store.sensors.setMicBusy(false)
              }
            } label: {
              Label("Dictate", systemImage: "mic")
            }
            Spacer()
            Button {
              Task {
                store.sensors.setMicBusy(true)
                await audio.sample()
                for label in audio.labels {
                  if let kind = SensorKind.sound(label) { store.sensors.detect(kind) }
                }
                store.sensors.setMicBusy(false)
              }
            } label: {
              Label("Hear a sound", systemImage: "waveform")
            }
          }
        }.buttonStyle(.borderless)
        if !audio.message.isEmpty { Text(audio.message).font(.caption) }
        if !audio.labels.isEmpty {
          Text(
            "If this sound concerns you, give it space. Check for a staffed place or an open exit; you can call for help below."
          ).font(.footnote)
          Button("Discard sound labels") {
            audio.labels = []
            audio.message = ""
          }
        }
        HStack {
          if UIImagePickerController.isSourceTypeAvailable(.camera) {
            Button {
              camera = true
            } label: {
              Label("Camera", systemImage: "camera")
            }
          }
          Spacer()
          PhotosPicker(selection: $selection, matching: .images) {
            Label("Choose photo", systemImage: "photo")
          }
        }.buttonStyle(.borderless)
        if let photo, let image = UIImage(data: photo) {
          Image(uiImage: image).resizable().scaledToFit().frame(maxHeight: 180)
          Button("Remove photo") {
            self.photo = nil
            selection = nil
          }
        }
        if !store.destination.isEmpty || store.reminder != nil || awareness.state.visit != nil {
          Toggle("Include my visit plan, destination and timer stage", isOn: $shareTrip)
        }
        Button {
          Task { await ask() }
        } label: {
          Label(
            photo == nil ? "Ask Jarvis" : "Send this photo and ask Jarvis",
            systemImage: "arrow.up.circle.fill")
        }.disabled(
          working || audio.working || (question.isEmpty && photo == nil && audio.labels.isEmpty))
        Text(
          "Your question, selected photo, sound labels and recent turns go to the paired Mac and its AI provider. Audio stays on the phone."
        ).font(.caption)
        if working { ProgressView() }
      }
      ForEach(conversation.reversed()) { turn in
        Section(turn.live ? "Jarvis" : "Offline guidance") {
          Text(turn.user).font(.footnote).foregroundStyle(.secondary)
          Text(turn.answer)
          if !campus.quiet { Button("Read aloud") { audio.speak(turn.answer) } }
        }
      }
      GuardAwarenessActions(review: { reviewingPickup = $0 }) { name in
        awareness.resumeArrival()
        resumedArrival = name
      }
      Section("Act now") {
        Button("Something feels wrong") { quickHelp = true }
        if store.reminder?.sensors?.contains("manual") == true {
          Button("Report a visual concern to my Mac and contact") { store.sensors.detect("visual") }
          Button("Report another sound to my Mac and contact") {
            store.sensors.detect("other_sound")
          }
        }
        Button(
          store.reminder == nil
            ? "Start a two-minute local check-in" : "Set next check-in to two minutes"
        ) {
          store.perform {
            if store.reminder == nil {
              try await store.start(minutes: 2, contact: nil)
            } else {
              try await store.change("shorten")
            }
          }
        }
        Button("Call or contact someone") { showingHelp = true }
      }
      Section("Situation guides") {
        NavigationLink("Get help here · school or hospital") { CampusView() }
        NavigationLink("Choose a safe contact today") { ContactChoiceView() }
        NavigationLink("Review repeated encounters") { EncounterReviewsView() }
        ForEach(Guide.all) { g in NavigationLink(g.name) { GuideView(guide: g) } }
      }
      if !conversation.isEmpty {
        Button("Clear conversation", role: .destructive) {
          conversation = []
          question = ""
          photo = nil
          audio.labels = []
          audio.stop()
        }
      }
    }.missionList().navigationTitle("Guard").navigationBarTitleDisplayMode(.inline).onChange(
      of: audio.transcript
    ) { _, value in question = value }
    .onChange(of: selection) { _, item in
      Task {
        if let d = try? await item?.loadTransferable(type: Data.self), let img = UIImage(data: d) {
          photo = sceneJPEG(img)
        }
      }
    }
    .onChange(of: campus.quiet) { _, quiet in
      if quiet {
        audio.stop()
        store.sensors.setMicBusy(false)
      }
    }
    .navigationDestination(item: $resumedArrival) { ArrivalView(suggestedName: $0) }
    .sheet(item: $reviewingPickup) { PickupReview(visit: $0) }
    .sheet(item: $changeVisit) { visit in
      NavigationStack {
        ChangeView(
          visitID: visit.id, observation: changedQuestion, kind: Self.changeKind(changedQuestion)
        )
        .toolbar { Button("Close") { changeVisit = nil } }
      }
    }
    .sheet(isPresented: $oneStep) {
      NavigationStack { OneStepView().toolbar { Button("Done") { oneStep = false } } }
    }
    .sheet(isPresented: $schoolHelp) {
      NavigationStack { SchoolEmergencyView().toolbar { Button("Done") { schoolHelp = false } } }
    }
    .sheet(isPresented: $camera) {
      SceneCamera { img in
        camera = false
        if let img { photo = sceneJPEG(img) }
      }
    }
    .sheet(isPresented: $showingHelp) {
      NavigationStack { HelpView().toolbar { Button("Done") { showingHelp = false } } }
    }
    .sheet(isPresented: $quickHelp) {
      NavigationStack {
        ImmediateHelpView(onAsk: {
          quickHelp = false
          Task { await ask(quick: true) }
        })
      }
    }
    .onDisappear {
      audio.speaker.stopSpeaking(at: .immediate)
      if audio.working {
        audio.stop()
        store.sensors.setMicBusy(false)
      }
    }

  }
  static func changeKind(_ text: String) -> ChangeKind {
    let q = text.lowercased()
    if ["separated", "lost my friend", "lost sight"].contains(where: q.contains) {
      return .separation
    }
    if ["pickup", "pick up", "pick-up", "my ride", "my driver", "meeting point"].contains(
      where: q.contains)
    {
      return .pickup
    }
    if ["entrance", "stairs", "steps", "exit", "route", "door"].contains(where: q.contains) {
      return .access
    }
    return .other
  }
  static func isChange(_ text: String) -> Bool {
    let q = text.lowercased()
    return q.contains("something changed")
      || (changeKind(q) != .other
        && [
          "closed", "moved", "changed", "blocked", "stairs", "separated", "lost", "fell through",
          "cancelled", "canceled",
        ].contains(where: q.contains))
  }
  static func offlineVisitReply(_ question: String, visit: AwarenessVisit?) -> String? {
    let words = question.lowercased()
    if ["emergency", "need help now", "immediate danger"].contains(where: words.contains) {
      return "If you need urgent help, use the emergency call when you can safely do so."
    }
    if ["step-free", "accessible exit", "wheelchair", "walker"].contains(where: words.contains) {
      return
        "Ask someone on staff which route from this floor works for you. Arriving here can display the question in large type."
    }
    switch changeKind(words) {
    case .separation:
      if let landmark = visit?.meetingPoint, !landmark.isEmpty {
        return "Your saved meeting point is " + landmark + ". Can you reach it safely?"
      }
      return "If you agreed on a meeting place and can reach it safely, use that plan."
    case .pickup where isChange(words):
      return "Propose a specific pickup point and ask your ride to agree to it."
    case .access where isChange(words):
      return "Ask staff which usable route starts from your location."
    default: return nil
    }
  }
  private func ask(quick: Bool = false) async {
    if campus.activeIncident
      || SchoolHelp.matches(
        question, school: SchoolHelp.roles.contains(campus.state?.role.id ?? ""))
    {
      audio.stop()
      schoolHelp = true
      return
    }
    let words = question.lowercased()
    if !quick && photo == nil && audio.labels.isEmpty {
      if words.contains("i feel overwhelmed") || words.contains("i’m overwhelmed")
        || words.contains("i'm overwhelmed")
      {
        audio.stop()
        oneStep = true
        return
      }
      if let v = awareness.state.visit, Self.isChange(words),
        !["emergency", "injured", "weapon", "fire alarm", "hurt", "attacking", "in danger"]
          .contains(where: words.contains)
      {
        changedQuestion = String(question.prefix(500))
        changeVisit = v
        return
      }
    }
    guard !working else { return }
    working = true
    defer { working = false }
    let q =
      quick
      ? "Something feels wrong. Help me choose a next step."
      : question.isEmpty
        ? "What do you notice, what is uncertain, and what practical options do I have?" : question
    var context = conversation.suffix(3).map { "User: " + $0.user + "\nJarvis: " + $0.answer }
      .joined(separator: "\n")
    if shareTrip {
      context += "\nDestination: " + store.destination + " · " + store.sharedBrief
      if let v = awareness.state.visit {
        context += "\nCurrent visit: " + v.name + ". Saved meeting point: " + v.meetingPoint
        if let p = v.proposal {
          context += ". Proposed pickup: " + p.point + ". Agreement: " + p.status.rawValue
        }
        if let c = v.change { context += ". Reported change: " + c.observation }
      }
      if let p = store.reminder { context += " · " + PingStage.at(.now, due: p.due).title }
    }
    if !quick && !audio.labels.isEmpty {
      context += "\nPossible on-device acoustic labels: " + audio.labels.joined(separator: ", ")
    }
    var payload: [String: Any] = [
      "response_style": awareness.state.attention.style, "question": String(q.prefix(4000)),
      "context": String(context.suffix(3000)),
    ]
    if !quick, let photo { payload["photo"] = photo.base64EncodedString() }
    let guide =
      Guide.all.first { g in g.keys.contains { q.lowercased().contains($0) } } ?? Guide.all.first
    do {
      let answer: GuardReply = try await store.api("v1/guard", payload)
      guard answer.available else { throw ClientError(answer.text) }
      conversation.append(Turn(user: q, answer: answer.text, live: answer.local != true))
    } catch {
      let local =
        photo == nil && audio.labels.isEmpty
        ? Self.offlineVisitReply(q, visit: awareness.state.visit) : nil
      conversation.append(
        Turn(
          user: q,
          answer: "Live analysis unavailable. "
            + (local ?? guide?.act.first
              ?? "Move toward a staffed place if safe and contact someone you trust."),
          live: false))
    }
    if !quick {
      question = ""
      photo = nil
      selection = nil
      audio.labels = []
      audio.message = ""
    }
  }
}
