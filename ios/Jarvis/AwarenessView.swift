import MessageUI
import SwiftUI

struct ArrivalView: View {
  let suggestedName: String
  @EnvironmentObject private var awareness: AwarenessStore
  @State private var name = ""
  @State private var kind = VisitKind.venue
  @State private var end = false
  @State private var reviewingPickup: AwarenessVisit?
  var body: some View {
    List {
      if let visit = awareness.state.visit {
        ConsolePanel(
          label: visit.kind.rawValue, title: visit.name,
          detail: visit.deferred
            ? "Arrival suggestions are saved for when you stop." : visit.kind.arrivalPrompt,
          symbol: "mappin.and.ellipse"
        ).panelRow()
        if visit.deferred {
          Button("I’ve stopped") { awareness.deferArrival(false) }
        } else {
          Button("Remind me when I stop") { awareness.deferArrival(true) }
          Section("My arrival details") {
            ForEach(VisitDetail.allCases, id: \.self) { field in
              NavigationLink {
                DetailEditor(field: field, visit: visit)
              } label: {
                VStack(alignment: .leading, spacing: 5) {
                  Text(field.rawValue).font(.headline)
                  if let d = visit.details[field.rawValue] {
                    Text(d.text)
                    Text(d.attribution + " · " + d.time.formatted()).font(.caption)
                  }
                }
              }
            }
            NavigationLink("Show an accessible-exit question") {
              StaffQuestion(
                text: "Which exit can I use from this floor if I need a step-free route?")
            }
          }
        }
        if let proposal = visit.proposal {
          PickupStatus(visit: visit, proposal: proposal) { reviewingPickup = visit }
        }
        if let c = visit.change, c.kind != .pickup { ChangeFollowup(visit: visit, change: c) }
        NavigationLink("Something changed") { ChangeView(visitID: visit.id) }
        Button("Finish this visit", role: .destructive) { end = true }
          .confirmationDialog(
            "Clear this visit’s local details and retire any shared pickup link?", isPresented: $end
          ) {
            Button("Finish and clear", role: .destructive) { awareness.end() }
          }
      } else {
        Section("New visit") {
          TextField("Venue or building", text: $name)
          Picker("Visit type", selection: $kind) {
            ForEach(VisitKind.allCases, id: \.self) { Text($0.rawValue) }
          }
          Button("Start this visit") { _ = awareness.start(name, kind: kind) }
            .disabled(AwarenessStore.clean(name).isEmpty || name.count > 160)
        }
        Text("Your arrival details stay on this iPhone and are available offline.").font(.footnote)
      }
      if !awareness.issue.isEmpty { Text(awareness.issue).foregroundStyle(.orange) }
    }.missionList().navigationTitle("Arriving here").navigationBarTitleDisplayMode(.inline)
      .onAppear { if name.isEmpty { name = suggestedName } }
      .sheet(item: $reviewingPickup) { PickupReview(visit: $0) }
  }
}

private struct DetailEditor: View {
  let field: VisitDetail
  let visit: AwarenessVisit
  @EnvironmentObject private var awareness: AwarenessStore
  @Environment(\.dismiss) private var dismiss
  @State private var text: String
  @State private var source: DetailSource
  @State private var who: String
  @State private var replace = false
  init(field: VisitDetail, visit: AwarenessVisit) {
    self.field = field
    self.visit = visit
    let old = visit.details[field.rawValue]
    _text = State(initialValue: old?.text ?? "")
    _source = State(initialValue: old?.source == .reply ? .planned : old?.source ?? .planned)
    _who = State(initialValue: old?.who ?? "")
  }
  var body: some View {
    Form {
      TextField("What did you find?", text: $text, axis: .vertical)
      Picker("Source", selection: $source) {
        ForEach([DetailSource.planned, .observed, .staff], id: \.self) { Text($0.rawValue) }
      }
      if source == .staff { TextField("Who confirmed it? Name or staff role", text: $who) }
      Button("Save detail") {
        if field == .meeting && awareness.state.visit?.proposal?.status == .pending {
          replace = true
        } else {
          save()
        }
      }.disabled(
        AwarenessStore.clean(text).isEmpty || text.count > 300
          || (source == .staff && (AwarenessStore.clean(who).isEmpty || who.count > 100)))
      if !awareness.issue.isEmpty { Text(awareness.issue) }
    }.navigationTitle(field.rawValue).confirmationDialog(
      "Replace the pending pickup with this local detail?", isPresented: $replace
    ) {
      Button("Replace pending pickup") { save() }
    }
  }
  private func save() {
    if awareness.record(field, text: text, source: source, who: who, visit: visit.id) { dismiss() }
  }
}

struct ChangeView: View {
  let visitID: UUID
  @EnvironmentObject private var awareness: AwarenessStore
  @Environment(\.dismiss) private var dismiss
  @State private var observation: String
  @State private var kind: ChangeKind
  @State private var point = ""
  init(visitID: UUID, observation: String = "", kind: ChangeKind = .pickup) {
    self.visitID = visitID
    _observation = State(initialValue: observation)
    _kind = State(initialValue: kind)
  }
  var body: some View {
    Form {
      if let v = awareness.state.visit, v.id == visitID {
        Section(v.name) {
          if !v.meetingPoint.isEmpty {
            LabeledContent("Saved meeting point", value: v.meetingPoint)
          }
          TextField("What changed?", text: $observation, axis: .vertical)
          Picker("Change", selection: $kind) {
            ForEach(ChangeKind.allCases, id: \.self) { Text($0.rawValue) }
          }
          if kind == .pickup { TextField("New pickup point", text: $point) }
          Button(kind == .pickup ? "Save proposed pickup" : "Choose my next step") {
            if awareness.change(kind, observation: observation, point: point, visit: visitID) {
              dismiss()
            }
          }.disabled(
            AwarenessStore.clean(observation).isEmpty || observation.count > 500
              || (kind == .pickup && (AwarenessStore.clean(point).isEmpty || point.count > 220)))
        }
        if !awareness.issue.isEmpty { Text(awareness.issue) }
      }
    }.navigationTitle("Something changed")
  }
}

struct ChangeFollowup: View {
  @EnvironmentObject private var awareness: AwarenessStore
  let visit: AwarenessVisit
  let change: PlanChange
  var body: some View {
    Section(change.kind.rawValue) {
      Text(change.observation)
      if change.finished {
        Label("You marked this step complete", systemImage: "checkmark.circle")
      } else if let next = change.nextStep {
        Text(next).font(.headline)
        if next.hasPrefix("Ask") {
          NavigationLink("Show my question") {
            StaffQuestion(
              text: change.kind == .access
                ? "Which route can I use from here? I need help finding an accessible entrance or exit."
                : "Could you help me decide where to go next?")
          }
        } else if change.kind == .access {
          NavigationLink("Call reception") { ReceptionCallView() }
        } else if change.kind == .separation && next == "Message my companion" {
          NavigationLink("Review my message") { CompanionUpdateView(meeting: visit.meetingPoint) }
        } else if change.kind == .other {
          NavigationLink("Open contact options") { HelpView() }
        } else if !visit.meetingPoint.isEmpty {
          Text(visit.meetingPoint)
        }
        Text("Did that work?")
        Button("Yes, that worked") { awareness.updateChange(change.id, next: next, finished: true) }
        Button("Try another option") { awareness.updateChange(change.id, next: nil) }
      } else {
        if change.kind == .separation && !visit.meetingPoint.isEmpty {
          Text("Saved landmark · " + visit.meetingPoint)
        }
        ForEach(change.kind.options, id: \.self) { next in
          Button(next) { awareness.updateChange(change.id, next: next) }
        }
      }
    }
  }
}

private struct ReceptionCallView: View {
  @Environment(\.openURL) private var openURL
  @State private var number = ""
  @State private var issue = ""
  var body: some View {
    Form {
      Text("Use the reception number on the venue’s sign or appointment information.")
      TextField("Reception number", text: $number).keyboardType(.phonePad)
      Button("Open Phone") {
        guard let normalized = DailyContact.normalized(number),
          let url = URL(string: "tel:" + normalized)
        else { return }
        openURL(url) { if !$0 { issue = "Phone could not start the call." } }
      }.disabled(DailyContact.normalized(number) == nil)
      if !issue.isEmpty { Text(issue) }
    }.navigationTitle("Call reception")
  }
}

private struct CompanionUpdateView: View {
  @EnvironmentObject private var phone: CompanionStore
  let meeting: String
  @State private var presenting = false
  @State private var recipient = ""
  @State private var issue = ""
  var body: some View {
    let text =
      meeting.isEmpty
      ? "We got separated. Where would you like to meet?"
      : "We got separated. Does our meeting point still work for you? " + meeting
    Form {
      Text(text)
      let number = phone.directNumber()
      Text(
        number.isEmpty ? "Choose a recipient in Messages." : "To · " + DailyContact.label(number))
      Button("Review in Messages") {
        if MFMessageComposeViewController.canSendText() {
          recipient = phone.directNumber()
          presenting = true
        } else {
          issue = "Messages is unavailable on this device."
        }
      }
      if !issue.isEmpty { Text(issue) }
    }.navigationTitle("Message my companion")
      .sheet(isPresented: $presenting) { PickupMessage(recipient: recipient, text: text) }
  }
}

private struct MessageDraft: Identifiable {
  let id = UUID()
  let visit: UUID
  let revision: Int
  let number, text: String
}

struct PickupStatus: View {
  let visit: AwarenessVisit
  let proposal: PickupProposal
  let review: () -> Void
  @EnvironmentObject private var awareness: AwarenessStore
  @EnvironmentObject private var phone: CompanionStore
  @Environment(\.openURL) private var openURL
  @State private var call = false
  @State private var dial = ""
  @State private var confirm = false
  @State private var problem = ""
  var body: some View {
    Section("Changed pickup") {
      if !proposal.original.isEmpty {
        Text("Previous meeting point · " + proposal.original).font(.footnote)
      }
      Text(proposal.point).font(.title3.bold())
      if proposal.status == .pending {
        Label("Awaiting confirmation", systemImage: "clock")
        if proposal.submitted {
          Text("Message submitted on this iPhone. Did they confirm?").font(.footnote)
        }
        Button(action: review) {
          Text("Review pickup message").frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        Button {
          dial = phone.directNumber()
          call = true
        } label: {
          Text("Call my pickup contact").frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        Button("I confirmed with them") { confirm = true }
        if proposal.linkOwner != nil {
          Button("Check for reply") {
            Task {
              let outcome = await awareness.refreshReplies(using: phone)
              if awareness.state.visit?.proposal?.status == .pending { problem = outcome }
            }
          }
          if let until = proposal.linkUntil, until <= Date() {
            Text("The reply link expired. Confirm directly or propose a new pickup.").font(
              .footnote)
          }
        }
      } else {
        Label(
          proposal.status == .recipient ? "Confirmed through the reply link" : "Confirmed by you",
          systemImage: "checkmark.circle.fill")
        if let at = proposal.confirmedAt { Text(at.formatted()).font(.caption) }
      }
      if !problem.isEmpty { Text(problem).font(.footnote) }
    }.confirmationDialog(
      "Did you confirm this exact pickup point with your companion?", isPresented: $confirm
    ) {
      Button("Confirm pickup point") {
        awareness.confirm(visit.id, revision: proposal.revision, by: .local)
      }
    } message: {
      Text(proposal.point)
    }
    .sheet(isPresented: $call) {
      NavigationStack {
        Form {
          TextField("Pickup contact number", text: $dial).keyboardType(.phonePad)
          Button("Open Phone") {
            if let number = DailyContact.normalized(dial), let url = URL(string: "tel:" + number) {
              openURL(url) { if !$0 { problem = "Phone could not start the call." } }
              call = false
            }
          }.disabled(DailyContact.normalized(dial) == nil)
        }.navigationTitle("Call pickup contact").toolbar { Button("Cancel") { call = false } }
      }
    }
  }
}

struct PickupReview: View {
  let visit: AwarenessVisit
  @EnvironmentObject private var phone: CompanionStore
  @EnvironmentObject private var awareness: AwarenessStore
  @Environment(\.dismiss) private var dismiss
  @State private var draft: MessageDraft?
  @State private var replyURL: URL?
  @State private var sharing = false
  @State private var problem = ""

  var body: some View {
    NavigationStack {
      Form {
        if let current = awareness.state.visit, current.id == visit.id,
          let proposal = current.proposal, proposal.revision == visit.proposal?.revision
        {
          Text(proposal.message)
          if proposal.status == .pending {
            let number = phone.directNumber()
            Text(
              number.isEmpty
                ? "Choose a recipient in Messages." : "To · " + DailyContact.label(number))
            if let replyURL, let until = proposal.linkUntil, until > .now {
              Label("Private reply link ready", systemImage: "link")
              Text("Link expires " + until.formatted()).font(.caption)
              ShareLink(item: proposal.message + "\n" + replyURL.absoluteString) {
                Label("Share pickup proposal", systemImage: "square.and.arrow.up")
              }
            }
            Button("Open Messages") { compose(number, proposal: proposal) }
            if phone.state.pickup_replies == true && replyURL == nil {
              Button("Include a private reply link") {
                sharing = true
                Task {
                  defer { sharing = false }
                  do {
                    replyURL = try await awareness.replyLink(for: current, using: phone)
                  } catch { problem = error.localizedDescription }
                }
              }.disabled(sharing)
              Text(
                "Anyone with the link can agree to this proposal for two hours. The Mac stores a receipt."
              ).font(.footnote)
            }
          } else {
            Label(
              proposal.status == .recipient
                ? "Confirmed through the reply link" : "Confirmed by you",
              systemImage: "checkmark.circle.fill")
          }
        } else {
          Text("This pickup proposal was replaced or the visit ended.")
        }
        if !problem.isEmpty { Text(problem) }
      }.navigationTitle("Pickup message").toolbar { Button("Done") { dismiss() } }
        .sheet(item: $draft) { d in
          PickupMessage(recipient: d.number, text: d.text) { result in
            if result == .sent {
              awareness.alterPickup(d.visit, d.revision) { $0.submitted = true }
              dismiss()
            }
            if result == .failed { problem = "Messages could not submit the pickup." }
          }
        }
    }
  }
  private func compose(_ number: String, proposal: PickupProposal) {
    guard MFMessageComposeViewController.canSendText() else {
      problem = "Messages is unavailable on this device. You can agree in person or by phone."
      return
    }
    guard awareness.state.visit?.id == visit.id,
      awareness.state.visit?.proposal?.revision == proposal.revision
    else { return }
    problem = ""
    let link = (proposal.linkUntil ?? .distantPast) > .now ? replyURL : nil
    draft = MessageDraft(
      visit: visit.id, revision: proposal.revision, number: number,
      text: proposal.message + (link.map { "\n" + $0.absoluteString } ?? ""))
  }
}

struct StaffQuestion: View {
  let text: String
  var body: some View {
    ScrollView {
      Text(text).font(.largeTitle.bold()).frame(maxWidth: .infinity, alignment: .leading).padding(
        28)
    }
    .background(Color.canvas).navigationTitle("Show to staff")
  }
}

struct OneStepView: View {
  @EnvironmentObject private var awareness: AwarenessStore
  @EnvironmentObject private var campus: CampusStore
  @State private var alternative = false
  @State private var showing = false
  var body: some View {
    let access =
      awareness.state.visit?.kind == .clinic || awareness.state.visit?.change?.kind == .access
    let request =
      access
      ? "Can you help me find a route I can use from here?"
      : "I need a little help. Could you stay with me while I decide what to do?"
    List {
      if campus.activeIncident {
        NavigationLink("Read current school instructions") { SchoolEmergencyView() }
      }
      Section {
        if alternative {
          Text("Reach someone you choose.").font(.largeTitle.bold())
          NavigationLink("Open my contact options") { HelpView() }
        } else {
          Text(access ? "Ask reception for a usable route." : "Show this to someone on staff.")
            .font(.largeTitle.bold())
          Button("Show my message") { showing = true }.buttonStyle(.borderedProminent)
        }
        Button("Give me a different step") { alternative.toggle() }
      }
      Section("Emergency help") {
        let number = Secrets.get("emergency-number").flatMap { $0.isEmpty ? nil : $0 } ?? "911"
        CampusCall(
          number: number, title: number == "911" ? "Call 911 (United States)" : "Emergency call",
          drill: campus.state?.site.drill == true)
      }
    }.missionList().navigationTitle("One step at a time")
      .navigationDestination(isPresented: $showing) { StaffQuestion(text: request) }
  }
}

struct AttentionColorLabel: View {
  let attention: Attention
  private var tint: Color {
    switch attention {
    case .elsewhere: return .white
    case .relaxed: return .yellow
    case .focused: return .orange
    case .alert: return .red
    case .overwhelmed: return .black
    }
  }
  var body: some View {
    HStack(spacing: 5) {
      Circle().fill(tint).overlay(Circle().stroke(.secondary, lineWidth: 1)).frame(
        width: 12, height: 12
      ).accessibilityHidden(true)
      Text(attention.colorName).font(.caption.bold())
    }
  }
}

struct AttentionView: View {
  @EnvironmentObject private var awareness: AwarenessStore
  @State private var oneStep = false
  var body: some View {
    List {
      Section("How do you feel?") {
        ForEach(Attention.allCases, id: \.self) { a in
          Button {
            awareness.feel(a)
            if a.style == "one_step" { oneStep = true }
          } label: {
            HStack {
              Label(a.rawValue, systemImage: a.icon)
              Spacer()
              if awareness.state.colors != .words
                && (awareness.state.colors == .five || a != .overwhelmed)
              {
                AttentionColorLabel(attention: a)
              }
              if awareness.state.attention == a {
                Image(systemName: "checkmark").accessibilityLabel("Selected")
              }
            }
          }
        }
      }
      Section("Display") {
        Picker(
          "Awareness colors",
          selection: Binding(get: { awareness.state.colors }, set: { awareness.model($0) })
        ) {
          ForEach(ColorModel.allCases, id: \.self) { Text($0.rawValue) }
        }
        Text("Your choice adjusts Guard’s reply length. You can change it any time.").font(
          .footnote)
        NavigationLink("Practice the color models") { AwarenessColorsLesson() }
      }
    }.missionList().navigationTitle("My attention")
      .navigationDestination(isPresented: $oneStep) { OneStepView() }
  }
}

struct GuardAwarenessActions: View {
  let review: (AwarenessVisit) -> Void
  let resume: (String) -> Void
  @EnvironmentObject var awareness: AwarenessStore
  @EnvironmentObject var phone: CompanionStore
  var body: some View {
    Section("My visit") {
      if let v = awareness.state.visit {
        if v.deferred {
          Button("I’ve stopped") { resume(v.name) }
        } else {
          NavigationLink("Arriving here · " + v.name) { ArrivalView(suggestedName: v.name) }
        }
        NavigationLink("Something changed") { ChangeView(visitID: v.id) }
        if !v.deferred { Button("Remind me when I stop") { awareness.deferArrival(true) } }
      } else {
        if let held = awareness.state.heldDestination {
          Button("I’ve stopped") { resume(held) }
        } else {
          NavigationLink("I’ve arrived") { ArrivalView(suggestedName: phone.destination) }
        }
      }
      NavigationLink("My attention") { AttentionView() }
    }
    if let v = awareness.state.visit {
      if let p = v.proposal { PickupStatus(visit: v, proposal: p) { review(v) } }
      if let c = v.change, c.kind != .pickup { ChangeFollowup(visit: v, change: c) }
    }
  }
}
