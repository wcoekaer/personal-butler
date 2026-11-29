import AVFAudio
import SwiftUI

struct CampusView: View {
  @EnvironmentObject private var store: CampusStore
  @Environment(\.scenePhase) private var phase
  @State private var link = ""
  @State private var signout = false
  var body: some View {
    Group {
      if let s = store.state {
        InstitutionHome(s: s).environmentObject(store)
          .toolbar { Button("Disconnect") { signout = true } }
          .confirmationDialog(
            "Remove this institution and its local drafts?", isPresented: $signout
          ) {
            Button("Disconnect institution", role: .destructive) { store.disconnect() }
          }
      } else {
        List {
          ConsolePanel(
            label: "School & hospital", title: "Get help here",
            detail: "Reach a person at your institution.", symbol: "person.2.wave.2.fill"
          ).panelRow()
          NavigationLink("School emergency help") { SchoolEmergencyView() }
          Section("Connect to an institution") {
            SecureField("Institution access link", text: $link).textInputAutocapitalization(.never)
              .autocorrectionDisabled()
            Button("Connect institution") {
              Task {
                await store.connect(link)
                if store.state != nil { link = "" }
              }
            }.disabled(store.working || link.isEmpty)
            Text(
              "Use the private link your school or hospital issued. On a shared tablet, open its kiosk link in the browser."
            ).font(.footnote)
            if !store.issue.isEmpty { Text(store.issue) }
          }
          Section("Explore role guides") {
            ForEach(CampusRole.all) { role in
              NavigationLink {
                RoleGuide(role: role)
              } label: {
                Label(role.name, systemImage: role.icon)
              }
            }
          }
        }.missionList()
      }
    }.navigationTitle("Get help here").navigationBarTitleDisplayMode(.inline)
      .task(id: phase) {
        guard phase == .active else { return }
        await store.monitor()
      }
  }
}

private struct RoleGuide: View {
  @EnvironmentObject var store: CampusStore
  let role: CampusRole
  @State private var card = false
  @State private var speech = AVSpeechSynthesizer()
  var body: some View {
    List {
      ConsolePanel(label: role.name, title: role.title, detail: role.guide, symbol: role.icon)
        .panelRow()
      Button("Show a private message") { card = true }
      if role.id == "elementary" && !store.quiet {
        Button("Read my choices aloud") { speech.speak(AVSpeechUtterance(string: role.guide)) }
      }
      if ["high", "college"].contains(role.id) { NavigationLink("Help me leave") { LeaveView() } }
      Text(
        "Offline role guide. Connect with your institution’s access link for local contacts, notices and requests."
      ).font(.footnote)
    }.missionList().navigationBarTitleDisplayMode(.inline)
      .onChange(of: store.quiet) { _, quiet in if quiet { speech.stopSpeaking(at: .immediate) } }
      .sheet(isPresented: $card) { QuietCard(message: role.card) }.onDisappear {
        speech.stopSpeaking(at: .immediate)
      }
  }
}
private struct QuietCard: View {
  let message: String
  @Environment(\.dismiss) var dismiss
  var body: some View {
    VStack(alignment: .leading, spacing: 28) {
      Spacer()
      Image(systemName: "bubble.left.fill").font(.largeTitle).foregroundStyle(.lagoon)
      Text(message).font(.largeTitle.bold()).accessibilityAddTraits(.isHeader)
      Spacer()
      Button("Done") { dismiss() }.buttonStyle(.bordered)
    }.padding(30).frame(maxWidth: .infinity, alignment: .leading).background(Color.canvas)
  }
}
struct CampusCall: View {
  let number, title: String
  let drill: Bool
  var body: some View {
    if drill {
      Label(title + " · practice number", systemImage: "phone").font(.footnote)
    } else if let url = URL(string: "tel:" + number) {
      Link(destination: url) { Label(title + " · " + number, systemImage: "phone.fill") }
    }
  }
}

private struct InstitutionHome: View {
  @EnvironmentObject var store: CampusStore
  let s: CampusState
  @State private var card = false
  @State private var speech = AVSpeechSynthesizer()
  var body: some View {
    List {
      if SchoolHelp.roles.contains(s.role.id) {
        ForEach(s.incidents ?? []) { b in SchoolBulletinRow(b: b) }
        NavigationLink("School emergency help") { SchoolEmergencyView() }
      }
      ConsolePanel(
        label: s.site.name, title: s.role.title, detail: s.role.guide, symbol: s.role.icon
      ).panelRow()
      if s.site.drill {
        Text("Practice institution · simulated requests and calls").foregroundStyle(.orange)
      }
      CampusCall(number: s.site.emergency, title: "Urgent call", drill: s.site.drill)
      if !store.online {
        Text("Offline · last confirmed " + s.now.instant.formatted()).foregroundStyle(.orange)
      }
      if !store.issue.isEmpty { Text(store.issue).font(.footnote) }
      if !s.notices.filter({ $0.expires > Date().timeIntervalSince1970 }).isEmpty {
        Section("Official notices") {
          ForEach(s.notices.filter { $0.expires > Date().timeIntervalSince1970 }) { n in
            VStack(alignment: .leading, spacing: 6) {
              Text(n.kind).font(.headline)
              Text(n.wording)
              Text(
                n.issuer + " · " + n.issued.instant.formatted() + " · until "
                  + n.expires.instant.formatted()
              ).font(.caption)
            }
          }
        }
      }
      Section("Your choices") {
        Button("Show a private message") { card = true }
        if s.role.id == "elementary" && !store.quiet {
          Button("Read my choices aloud") {
            speech.speak(
              AVSpeechUtterance(
                string: s.role.guide + " Your choices are "
                  + s.services.map(\.name).joined(separator: ", ")))
          }
        }
        if ["high", "college"].contains(s.role.id) {
          NavigationLink("Arrange my own ride") { LeaveView() }
        }
        ForEach(s.services) { service in
          NavigationLink {
            ServiceView(s: s, service: service)
          } label: {
            VStack(alignment: .leading) {
              Text(service.name)
              Text(service.hours).font(.caption).foregroundStyle(.secondary)
            }
          }
        }
      }
      if let draft = store.pending {
        Section("Awaiting institution confirmation") {
          Text(draft.recipient)
          Text(draft.message)
          if !draft.place.isEmpty { Text(draft.place) }
          Button("Retry this request") { Task { await store.submit(draft) } }.disabled(
            store.working)
          Button("Remove local draft", role: .destructive) { store.discardDraft() }
          Text(
            "A lost reply can leave a sent request unconfirmed. Retrying uses the same request ID."
          ).font(.footnote)
        }
      }
      if !s.requests.isEmpty {
        Section("Your requests") {
          ForEach(s.requests) { r in RequestRow(r: r, s: s, staff: false) }
        }
      }
      if s.staff {
        Section("Staff response queue") {
          Button(s.on_duty ? "Go off duty" : "Go on duty") {
            Task { await store.send(["op": "duty", "available": !s.on_duty]) }
          }
          if s.queue.isEmpty { Text("No requests for your teams.") }
          ForEach(s.queue) { r in RequestRow(r: r, s: s, staff: true) }
        }
      }
      if !s.groups.isEmpty {
        Section("Class accountability") {
          ForEach(s.groups) { group in NavigationLink(group.name) { RollView(groupID: group.id) } }
        }
      }
      Section("Institution instructions") {
        Text(s.site.instructions)
        Text(
          (s.site.valid_until < Date().timeIntervalSince1970
            ? "Verification expired · " : "Reviewed by ") + s.site.verifier + " · "
            + s.site.reviewed.instant.formatted() + ". Valid through "
            + s.site.valid_until.instant.formatted()
        ).font(.footnote)
      }
      if s.publisher && s.role.id == "teacher" {
        NavigationLink("Publish school incident") { SchoolBulletinForm(current: nil) }
        ForEach((s.incidents ?? []).filter { $0.office }) { incident in
          NavigationLink("Update " + incident.title) { SchoolBulletinForm(current: incident) }
        }
      }
      if s.publisher { NavigationLink("Publish official notice") { NoticeForm() } }
    }.missionList().sheet(isPresented: $card) { QuietCard(message: s.role.card) }
      .onChange(of: store.quiet) { _, quiet in if quiet { speech.stopSpeaking(at: .immediate) } }
      .onDisappear { speech.stopSpeaking(at: .immediate) }
  }
}

private struct ServiceView: View {
  @EnvironmentObject var store: CampusStore
  @Environment(\.dismiss) var dismiss
  let s: CampusState, service: CampusService
  @State private var message = ""
  @State private var place = ""
  @State private var draft: CampusDraft?
  var body: some View {
    Form {
      Section(service.name) {
        Text(service.instructions)
        Text(service.hours)
        Text(service.accessibility)
        if service.mode == "queue" {
          Text(
            store.online && service.responders_online > 0
              ? "Staff marked on duty · " + String(service.responders_online)
              : "No current on-duty confirmation. Use the fallback for time-sensitive help.")
        }
        if let end = service.staffed_until, end > Date().timeIntervalSince1970,
          let place = service.waiting_place
        {
          Text(
            "Staffed waiting place · " + place + " · confirmed through " + end.instant.formatted())
        }
        CampusCall(number: service.fallback, title: "Fallback contact", drill: s.site.drill)
        CampusCall(number: s.site.emergency, title: "Urgent call", drill: s.site.drill)
      }
      if service.mode == "queue" {
        Section("Request assistance") {
          TextField("What should they know? (optional)", text: $message, axis: .vertical)
          TextField("Meeting point or desk (optional)", text: $place)
          Button("Preview recipient and message") {
            draft = CampusDraft(
              id: UUID(), service: service.id, recipient: service.name, message: message,
              place: place, routing: service.routing)
          }
          .disabled(
            store.pending != nil || message.count > 600 || place.count > 120
              || s.site.valid_until < Date().timeIntervalSince1970)
          Text(
            "Only the selected service receives these fields. A staff member can accept and reply."
          ).font(.footnote)
        }
      }
    }.missionList().navigationTitle(service.name).navigationBarTitleDisplayMode(.inline)
      .sheet(item: $draft) { value in
        NavigationStack {
          Form {
            Section("Recipient") { Text(value.recipient) }
            Section("Message") {
              Text(value.message.isEmpty ? "No message entered" : value.message)
            }
            Section("Meeting point") {
              Text(value.place.isEmpty ? "No meeting point entered" : value.place)
            }
            Button("Send request") {
              Task {
                await store.submit(value)
                draft = nil
                dismiss()
              }
            }.disabled(store.working)
            Button("Return to editing") { draft = nil }
          }.navigationTitle("Review request")
        }
      }
  }
}

private struct RequestRow: View {
  @EnvironmentObject var store: CampusStore
  let r: CampusRequest, s: CampusState, staff: Bool
  @State private var action = ""
  @State private var reply = ""
  var body: some View {
    VStack(alignment: .leading, spacing: 7) {
      Text(r.recipient).font(.headline)
      Text(r.statusLine).foregroundStyle(.lagoon)
      if !r.message.isEmpty { Text(r.message) }
      if !r.place.isEmpty { Text("Meeting point · " + r.place) }
      if !r.reply.isEmpty { Text("Staff reply · " + r.reply) }
      Text(r.updated.instant.formatted()).font(.caption)
      CampusCall(number: r.fallback, title: "Fallback contact", drill: s.site.drill)
      if staff {
        if r.status == "sent" || r.reassignable == true {
          Button("Accept request") { action = "accept" }
        } else if r.owner == s.actor && r.status == "accepted" {
          Button("Send an update") { action = "reply" }
          Button("Close request") { action = "close" }
        }
      }
    }.buttonStyle(.borderless).alert(
      "Update this request",
      isPresented: Binding(get: { !action.isEmpty }, set: { if !$0 { action = "" } }),
      presenting: action
    ) { op in
      TextField("Reply to requester", text: $reply)
      Button("Confirm") {
        let text = reply
        reply = ""
        Task { await store.send(["op": op, "id": r.id, "reply": text]) }
      }
      Button("Cancel", role: .cancel) {}
    } message: { _ in
      Text("The requester can see your name, response and status.")
    }
  }
}

private struct RollView: View {
  @Environment(\.scenePhase) private var phase
  @EnvironmentObject var store: CampusStore
  let groupID: String
  var body: some View {
    List {
      if let s = store.state, let g = s.groups.first(where: { $0.id == groupID }) {
        CampusCall(number: s.site.emergency, title: "Urgent call", drill: s.site.drill)
        if let roll = g.roll {
          ForEach(g.marks) { m in
            VStack(alignment: .leading, spacing: 7) {
              Text(m.name).font(.headline)
              Text(
                m.state == "handoff"
                  ? "Awaiting receiving adult"
                  : m.state == "unchecked" ? "Unconfirmed" : m.state.capitalized)
              if m.assistance == 1 { Text("Assistance requested").foregroundStyle(.orange) }
              Menu("Record observation") {
                Button("Present") { mark(g, roll, m, "present") }
                Button(m.assistance == 1 ? "Assistance resolved" : "Needs assistance") {
                  mark(g, roll, m, m.assistance == 1 ? "assistance_resolved" : "needs_assistance")
                }
                Button("Unaccounted for") { mark(g, roll, m, "unaccounted") }
                ForEach(g.people) { p in
                  Button("Request handoff to " + p.name) { mark(g, roll, m, "handoff", p.id) }
                }
                if m.state == "handoff" && m.receiver == s.actor {
                  Button("Confirm with me") { mark(g, roll, m, "confirmed") }
                }
              }
            }
          }
          Button("Close completed roll call") {
            Task { await store.send(["op": "close_roll", "group": g.id, "roll": roll]) }
          }.disabled(
            !store.online
              || !g.marks.allSatisfy {
                ["present", "confirmed"].contains($0.state) && $0.assistance != 1
              })
        } else {
          Button("Start roll call") {
            Task { await store.send(["op": "open_roll", "group": g.id]) }
          }.disabled(!store.online)
        }
        ForEach(store.observations.filter { $0.group == g.id }) { o in
          VStack(alignment: .leading) {
            Text("Awaiting transmission · " + o.student + " · " + o.state).foregroundStyle(.orange)
            Button("Retry observation") { Task { await store.retry(o) } }
            Button("Discard local observation") { store.discard(o) }
          }.buttonStyle(.borderless)
        }
        if !store.issue.isEmpty { Text(store.issue) }
      }
    }.missionList().navigationTitle("Class accountability").task(id: phase) {
      if phase == .active { await store.monitor() }
    }
  }
  func mark(
    _ g: CampusGroup, _ roll: String, _ m: CampusMark, _ state: String, _ receiver: String = ""
  ) {
    Task {
      await store.observe(
        CampusObservation(
          group: g.id, roll: roll, student: m.id, state: state, receiver: receiver,
          revision: m.revision))
    }
  }
}

private struct NoticeForm: View {
  @EnvironmentObject var store: CampusStore
  @Environment(\.dismiss) var dismiss
  @State private var kind = "Notice"
  @State private var wording = ""
  @State private var minutes = 60
  @State private var roles = Set<String>()
  @State private var preview = false
  @State private var noticeID = UUID()
  var body: some View {
    Form {
      Picker("Type", selection: $kind) {
        ForEach(["Notice", "Emergency", "All clear", "Reunification", "Drill"], id: \.self) {
          Text($0)
        }
      }
      if kind == "Emergency" || kind == "All clear" {
        Text(
          "For a school emergency or all-clear, use Publish school incident and select the matching incident."
        )
      }
      TextField("Exact official wording", text: $wording, axis: .vertical)
      Stepper("Expires in \(minutes) minutes", value: $minutes, in: 5...1440, step: 5)
      Section("Audience") {
        ForEach(CampusRole.all) { role in
          Toggle(
            role.name,
            isOn: Binding(
              get: { roles.contains(role.id) },
              set: { if $0 { roles.insert(role.id) } else { roles.remove(role.id) } }))
        }
      }
      Button("Preview notice") { preview = true }.disabled(
        roles.isEmpty || wording.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
          || wording.count > 2000)
      if !store.issue.isEmpty { Text(store.issue) }
    }.navigationTitle("Official notice").confirmationDialog(
      "Publish " + kind + "?", isPresented: $preview
    ) {
      Button("Publish official wording") {
        Task {
          if await store.send([
            "op": "notice", "id": noticeID.uuidString, "kind": kind, "wording": wording,
            "roles": roles.sorted(), "minutes": minutes,
          ]) {
            dismiss()
          }
        }
      }
    } message: {
      Text(wording + "\n" + roles.sorted().joined(separator: ", ") + " · \(minutes) minutes")
    }
  }
}

struct SchoolBulletinRow: View {
  @EnvironmentObject var campus: CampusStore
  let b: SchoolBulletin
  var body: some View {
    Section(b.title) {
      Text(b.wording).font(.headline).textSelection(.enabled)
      Text(b.issuer + " · issued " + b.issued.instant.formatted()).font(.footnote)
      Text("Received by Jarvis " + b.received.instant.formatted()).font(.footnote)
      if !b.active, b.phase != "all_clear", let text = b.clear_wording, let issuer = b.clear_issuer,
        let time = b.clear_issued
      {
        Text("Official all-clear · " + issuer + " · " + time.instant.formatted()).font(.footnote)
        Text(text)
      }
      TimelineView(.periodic(from: .now, by: 5)) { tick in
        if b.active && (!campus.online || tick.date.timeIntervalSince1970 >= b.review_at) {
          Text(
            "Last confirmed instruction. Check the school’s other official channels. An official all-clear is still outstanding."
          ).foregroundStyle(.orange)
        }
      }
    }
  }
}

struct SchoolEmergencyView: View {
  @EnvironmentObject var campus: CampusStore
  var body: some View {
    List {
      if campus.state?.site.drill == true {
        Text("DRILL · practice calls disabled").foregroundStyle(.orange)
      }
      ForEach(campus.state?.incidents ?? []) { b in SchoolBulletinRow(b: b) }
      Section("If you hear shots at school") {
        Text(campus.state?.role.id == "elementary" ? SchoolHelp.child : SchoolHelp.guidance)
        CampusCall(
          number: "911", title: "Call 911 (United States)", drill: campus.state?.site.drill == true)
        Text(SchoolHelp.calling)
      }
      if campus.state?.role.id == "family" {
        Text(
          "Wait for the district’s reunification instructions before going to pick up your child.")
      }
      if campus.state?.role.id == "teacher" {
        Text(
          "When safe, record firsthand observations in your assigned roll. A student who hasn’t checked in stays unconfirmed."
        )
      }
      Section("Quiet on this iPhone") {
        Toggle(
          "Pause my routine Jarvis cues",
          isOn: Binding(get: { campus.quiet }, set: { campus.setPersonalQuiet($0) })
        )
        .disabled(campus.autoQuiet)
        Text(
          "Students’ and staff members’ phones pause Jarvis timer sounds, vibrations, rescue calls and spoken prompts during a received school emergency. Caregivers can choose quiet mode here. Authorized Mac contact plans and the district’s usual alerts continue."
        ).font(.footnote)
      }
      if campus.state?.incidents?.isEmpty != false {
        Text(
          "No verified school incident is displayed. Follow staff and first responders if you need help now."
        )
      }
      if let s = campus.state {
        Text(
          (campus.online ? "Jarvis server checked " : "Offline · last Jarvis response ")
            + s.now.instant.formatted()
        ).font(.footnote)
      }
    }.missionList().navigationTitle("School emergency help")
  }
}

private struct SchoolBulletinForm: View {
  @EnvironmentObject var campus: CampusStore
  @Environment(\.dismiss) var dismiss
  let current: SchoolBulletin?
  @State private var phase: String
  @State private var wording = ""
  @State private var overrides: [String: String] = [:]
  @State private var minutes = 30
  @State private var draftID = UUID().uuidString
  @State private var payload: [String: Any]?
  @State private var preview = false
  init(current: SchoolBulletin?) {
    self.current = current
    _phase = State(
      initialValue: current.map { $0.active ? "update" : "reunification" } ?? "emergency")
  }
  var phases: [String] {
    current.map { $0.active ? ["update", "reunification", "all_clear"] : ["reunification"] } ?? [
      "emergency"
    ]
  }
  var body: some View {
    Form {
      if campus.state?.site.drill == true { Text("DRILL · practice institution") }
      Picker("Bulletin type", selection: $phase) {
        ForEach(phases, id: \.self) { p in Text(SchoolBulletin.phases[p] ?? p).tag(p) }
      }
      TextField("Exact instruction for all school audiences", text: $wording, axis: .vertical)
      DisclosureGroup("School-approved wording by audience") {
        ForEach(CampusRole.all.filter { SchoolHelp.roles.contains($0.id) }) { role in
          TextField(
            role.name,
            text: Binding(get: { overrides[role.id] ?? "" }, set: { overrides[role.id] = $0 }),
            axis: .vertical)
        }
      }
      Stepper("Review in \(minutes) minutes", value: $minutes, in: 5...1440, step: 5)
      Button("Preview bulletin") {
        let now = (payload?["issued"] as? Double) ?? Date().timeIntervalSince1970
        payload = [
          "incident": current?.id ?? draftID, "revision": (current?.revision ?? 0) + 1,
          "phase": phase, "issued": now, "review_at": now + Double(minutes * 60),
          "wording": wording,
          "audiences": overrides.filter {
            !$0.value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
          },
          "drill": campus.state?.site.drill == true,
        ]
        preview = true
      }.disabled(wording.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !campus.online)
      if !campus.issue.isEmpty { Text(campus.issue) }
    }.navigationTitle("Publish school incident").confirmationDialog(
      SchoolBulletin.phases[phase] ?? phase, isPresented: $preview
    ) {
      Button("Publish official bulletin") {
        if let payload {
          Task {
            if await campus.send(["op": "school_incident", "bulletin": payload]) { dismiss() }
          }
        }
      }
    } message: {
      Text(
        ([wording] + overrides.sorted { $0.key < $1.key }.map { $0.key + " · " + $0.value } + [
          phase == "all_clear"
            ? "Publishing explicitly ends this incident."
            : "The review time does not end the incident."
        ]).joined(separator: "\n"))
    }
  }
}
