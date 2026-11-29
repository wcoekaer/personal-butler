import MessageUI
import SwiftUI

struct DailyContact: Codable {
  let number: String
  let expires: Date

  init(number: String, now: Date = .now, calendar: Calendar = .current) {
    self.number = number
    expires = calendar.dateInterval(of: .day, for: now)!.end
  }

  func active(at date: Date) -> Bool { date < expires }

  static func normalized(_ input: String) -> String? {
    let value = input.filter { !$0.isWhitespace && !"()-".contains($0) }
    guard value.range(of: #"^\+?[0-9]{7,15}$"#, options: .regularExpression) != nil else {
      return nil
    }
    return value
  }
  static func label(_ number: String) -> String {
    number.isEmpty ? "Nobody" : "Number ending " + String(number.suffix(4))
  }
}

struct ContactChoiceView: View {
  @EnvironmentObject var store: CompanionStore
  @State private var number = ""
  @State private var receipt = ""
  @State private var target = ""
  @State private var preview: Plan?

  var body: some View {
    Form {
      Section {
        TimelineView(.periodic(from: .now, by: 1)) { tick in
          LabeledContent(
            "Current choice", value: DailyContact.label(store.directNumber(at: tick.date)))
          if let choice = store.directChoice, choice.active(at: tick.date) {
            Text(
              "This choice ends " + choice.expires.formatted()
                + ". Your saved default then applies."
            ).font(.footnote)
          }
        }
        TextField("Phone number for today", text: $number).keyboardType(.phonePad)
        Button("Use this number today") {
          if let normalized = DailyContact.normalized(number) {
            save(DailyContact(number: normalized))
          }
        }.disabled(DailyContact.normalized(number) == nil)
        Button("Choose nobody today") { save(DailyContact(number: "")) }
        if store.directChoice != nil { Button("Restore my usual choice") { save(nil) } }
        if !receipt.isEmpty { Text(receipt).font(.footnote) }
      } header: {
        Text("Direct calls and messages")
      } footer: {
        Text(
          "This choice stays on your iPhone. Opening the message composer lets you review its contents."
        )
      }
      Section {
        if let plan = store.state.plans.first(where: { ["armed", "muted"].contains($0.status) }) {
          Text("Last confirmed recipient · " + (plan.contact.isEmpty ? "Nobody" : plan.contact))
          if store.state.recipient_capable == true && store.state.read_only != true {
            Picker("New trip recipient", selection: $target) {
              Text("Nobody").tag("")
              ForEach(store.state.contacts, id: \.name) {
                Text($0.name + " " + $0.masked).tag($0.name)
              }
            }
            Button("Preview trip change") { preview = plan }
              .disabled(target == plan.contact || !store.live || store.pending)
          }
        } else {
          Text("Choose a trip recipient when starting a check-in.")
        }
      } header: {
        Text("Automatic trip alerts")
      } footer: {
        Text(
          "Jarvis uses the contact authorized for each trip until you change or finish that trip.")
      }
    }.missionList().navigationTitle("Safe contact today")
      .alert(
        "Change automatic trip alerts?",
        isPresented: Binding(get: { preview != nil }, set: { if !$0 { preview = nil } }),
        presenting: preview
      ) { plan in
        Button("Apply to this trip") {
          store.perform { try await store.changeRecipient(plan, to: target) }
        }
        Button("Cancel", role: .cancel) {}
      } message: { plan in
        Text(
          (target.isEmpty
            ? "Pause trip texts and sensor monitoring. The local timer continues."
            : "Send overdue check-in texts with a receipt code to " + target + "."
              + ((plan.sensors ?? []).isEmpty
                ? "" : " Sensor texts include the device name, detection and any measured impact."))
            + " Waiting sensor texts are cancelled. A text already being submitted can still arrive."
        )
      }
  }
  private func save(_ choice: DailyContact?) {
    do {
      try store.setDailyContact(choice)
      number = ""
      receipt = "Saved on this iPhone."
    } catch { store.error = error.localizedDescription }
  }
}

struct PickupMessage: UIViewControllerRepresentable {
  let recipient: String
  let text: String
  var onResult: ((MessageComposeResult) -> Void)? = nil
  @Environment(\.dismiss) var dismiss
  class Coordinator: NSObject, MFMessageComposeViewControllerDelegate {
    let finish: (MessageComposeResult) -> Void
    init(_ finish: @escaping (MessageComposeResult) -> Void) { self.finish = finish }
    func messageComposeViewController(
      _ controller: MFMessageComposeViewController, didFinishWith result: MessageComposeResult
    ) { finish(result) }
  }
  func makeCoordinator() -> Coordinator {
    Coordinator { result in
      dismiss()
      onResult?(result)
    }
  }
  func makeUIViewController(context: Context) -> MFMessageComposeViewController {
    let composer = MFMessageComposeViewController()
    composer.recipients = recipient.isEmpty ? [] : [recipient]
    composer.body = text
    composer.messageComposeDelegate = context.coordinator
    return composer
  }
  func updateUIViewController(_ controller: MFMessageComposeViewController, context: Context) {}
}

struct LeaveView: View {
  @EnvironmentObject var store: CompanionStore
  @Environment(\.openURL) var openURL
  @State private var destination = ""
  @State private var mode = "r"
  @State private var pickup = ""
  @State private var compose: Draft?
  @State private var failure = ""
  @State private var advice = ""
  struct Draft: Identifiable {
    let id = UUID()
    let recipient, text: String
  }
  static func route(_ place: String, mode: String) -> URL? {
    let value = place.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !value.isEmpty, ["w", "d", "r"].contains(mode) else { return nil }
    var parts = URLComponents(string: "https://maps.apple.com/")!
    parts.queryItems = [
      URLQueryItem(name: "daddr", value: value), URLQueryItem(name: "dirflg", value: mode),
    ]
    return parts.url
  }
  var body: some View {
    let text = "Can you help me get a ride?" + (pickup.isEmpty ? "" : " Meet me at " + pickup + ".")
    Form {
      Section {
        Text("You can step away now. If it helps, wait near staff while arranging your own ride.")
        NavigationLink("Rescue call") { RescueCallView() }
      }
      Section("Independent transport") {
        let backup = store.reminder?.backup ?? store.backup
        if !backup.isEmpty {
          Label(backup, systemImage: "arrow.triangle.branch")
        }
        TextField("Where would you like to go?", text: $destination)
        Picker("Route", selection: $mode) {
          Text("Transit").tag("r")
          Text("Walking").tag("w")
          Text("Driving").tag("d")
        }.pickerStyle(.segmented)
        Button("Open route in Maps") {
          if let url = Self.route(destination, mode: mode) {
            openURL(url) { if !$0 { failure = "Maps could not open the route." } }
          }
        }.disabled(Self.route(destination, mode: mode) == nil)
        Button("Ask Guard about other ways to leave") {
          store.perform {
            let reply: GuardReply = try await store.api(
              "v1/guard",
              ["question": "How can I leave independently if my first ride falls through?"])
            advice = reply.text
          }
        }.disabled(!store.live || store.pending)
        if !advice.isEmpty { Text(advice) }
      }
      Section("Ask for a pickup") {
        NavigationLink("Choose a safe contact today") { ContactChoiceView() }
        TextField("Pickup point (optional)", text: $pickup)
        Text(text)
        TimelineView(.periodic(from: .now, by: 1)) { tick in
          let recipient = store.directNumber(at: tick.date)
          LabeledContent("To", value: DailyContact.label(recipient))
          Button("Review in Messages") {
            guard !recipient.isEmpty, recipient == store.directNumber() else { return }
            if MFMessageComposeViewController.canSendText() {
              compose = Draft(recipient: recipient, text: text)
            } else {
              failure = "Messaging is unavailable on this device."
            }
          }.disabled(recipient.isEmpty)
        }
        if !failure.isEmpty { Text(failure).font(.footnote) }
      }
    }.missionList().navigationTitle("Help me leave").navigationBarTitleDisplayMode(.inline)
      .sheet(item: $compose) { draft in PickupMessage(recipient: draft.recipient, text: draft.text)
      }
  }
}
