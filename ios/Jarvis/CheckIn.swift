import SwiftUI

struct CheckInView: View {
  @EnvironmentObject var store: CompanionStore
  @State private var review = ""
  @State private var minutes = 30
  @State private var contact = ""
  @State private var sharing = "off"
  @State private var watchMotion = false
  @State private var watchSound = false
  @State private var reportVisual = false
  @State private var sharePortal = false
  private var sensorTypes: [String] {
    contact.isEmpty
      ? []
      : [(watchMotion, "motion"), (watchSound, "sound"), (reportVisual, "manual")].compactMap {
        $0.0 ? $0.1 : nil
      }
  }
  @State private var authorize = false
  @State private var code = ""
  @State private var confirmation: Plan?
  var body: some View {
    Form {
      if let current = store.reminder {
        Section("Your check-in") {
          TimelineView(.periodic(from: .now, by: 1)) { tick in
            let stage = PingStage.at(tick.date, due: current.due)
            StagePanel(stage: stage, interval: current.due.timeIntervalSince(tick.date))

          }
          if let place = current.place, !place.isEmpty { Text(place) }
          if let backup = current.backup, !backup.isEmpty {
            Label(backup, systemImage: "arrow.triangle.branch")
          }
          if current.sharing != nil {
            Text(
              store.pingStatus.isEmpty
                ? "Location session · last receipt in Jarvis" : store.pingStatus)
            if let fix = store.state.position, fix.trip == current.key {
              if let observed = fix.observed {
                Text(
                  "Last location " + observed.instant.formatted()
                    + (fix.accuracy.map { " · ±" + String(Int($0)) + " m" } ?? "")
                ).font(.caption)
              }
              if let confirmed = fix.confirmed {
                Text("Last I’m OK " + confirmed.instant.formatted()).font(.caption)
              }
            }
            Button("I’m OK · send my location") { store.tracker.confirm() }
            Button("Stop location sharing") { store.perform { try await store.disableSharing() } }
          }
          Label(current.due.formatted(date: .abbreviated, time: .shortened), systemImage: "timer")
            .font(.title2)
          Text(store.localReceipt).font(.subheadline)
          if let name = current.contact {
            Text(name.isEmpty ? "Nobody receives trip texts" : "Chosen contact · " + name)
            if store.state.recipient_capable == true {
              NavigationLink("Review trip recipient") { ContactChoiceView() }
            }
            Text(
              store.state.plans.first(where: { $0.id == current.key })?.outcome
                ?? "Server acceptance unconfirmed"
            )
            .font(.subheadline).foregroundStyle(.orange)
          } else {
            Text("Only this iPhone will remind you.").font(.footnote).foregroundStyle(.secondary)
          }
          Button("I’m here · finish") { change("finish") }
          Button("Extend 15 minutes") { change("extend") }
          Button("Cancel check-in", role: .destructive) { change("cancel") }
        }.disabled(store.pending)
      } else {
        ConsolePanel(
          label: "Trip timer", title: "Check in",
          detail: "Set a deadline and choose who hears from you.", symbol: "timer"
        ).panelRow()
        Section {
          TextField("Going to… place and city", text: $store.destination)
          TextField("Backup ride or meeting point (optional)", text: $store.backup)
          NavigationLink("Prepare destination briefing") { JourneyView() }
          Picker("Send location to my paired Mac", selection: $sharing) {
            Text("Off").tag("off")
            Text("Only when I tap I’m OK").tag("manual")
            Text("During this trip").tag("trip")
          }.disabled(!store.live || store.state.read_only == true)
          if sharing != "off" {
            if store.state.portal_capable == true {
              Toggle("Include this location in the encrypted web portal", isOn: $sharePortal)
            }
            Text(
              "The Mac keeps your latest fix until red alert or until you stop sharing. Automatic updates show device location. Only a tap confirms you’re OK."
            ).font(.caption)
          }
          Picker("Remind me in", selection: $minutes) {
            ForEach([1, 5, 15, 30, 60, 120, 240], id: \.self) { Text("\($0) min").tag($0) }
          }
          .accessibilityIdentifier("checkInDuration")
          Picker("If I miss it", selection: $contact) {
            Text("Remind only me").tag("")
            ForEach(store.state.contacts, id: \.name) {
              Text("Text " + $0.name + " " + $0.masked).tag($0.name)
            }
          }
          .accessibilityIdentifier("checkInContact")
          if !contact.isEmpty && store.state.sensor_capable == true {
            Toggle("Detect phone impacts", isOn: $watchMotion)
            Toggle("Listen for safety sounds", isOn: $watchSound)
            Toggle("Enable visual and sound report button", isOn: $reportVisual)
            if !sensorTypes.isEmpty {
              Text(
                "While Jarvis is open, each alert sends its label and any peak g reading to your Mac and its encrypted household portal. The Mac gives you 30 seconds to cancel before texting "
                  + contact + ". Motion and listening pause when locked or in the background."
              ).font(.footnote)
            }
          }
          Button("Start check-in") {
            if contact.isEmpty && sharing == "off" { start() } else { authorize = true }
          }.disabled(store.pending || ((!contact.isEmpty || sharing != "off") && !store.live))
        } header: {
          Text("New check-in")
        } footer: {
          Text(
            contact.isEmpty
              ? "The iPhone schedules a local reminder, including while Jarvis is offline."
              : "Jarvis must accept the deadline. At red alert, ten minutes after the deadline, it will submit one text to this contact unless you finish, cancel or extend on the Mac connection."
          )
        }
      }
      if store.reminder?.sensors != nil || !(store.state.sensor_alerts ?? []).isEmpty {
        SensorStatusView(sensors: store.sensors)
      }
      if let place = store.reviewPlace {
        Section("After the visit") {
          if !place.isEmpty { Text(place) }
          TextField(
            "What changed? What helped? What would you change next time?", text: $review,
            axis: .vertical)
          Button("Save private review") {
            store.perform {
              try store.replaceNotes(
                store.notes + [
                  Note(
                    text: "Trip review" + (place.isEmpty ? "" : " · " + place) + "\n" + review,
                    expires: Date().addingTimeInterval(7 * 86400))
                ])
              store.reviewPlace = nil
              review = ""
            }
          }.disabled(review.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
          Button("Dismiss") {
            store.reviewPlace = nil
            review = ""
          }
        }
      }
      if !store.state.plans.isEmpty {
        Section("Server receipts") {
          if let at = store.privateUpdated {
            Text("Last confirmed " + at.formatted()).font(.caption).foregroundStyle(.secondary)
          }
          ForEach(store.state.plans) { plan in
            VStack(alignment: .leading, spacing: 6) {
              Text((plan.contact.isEmpty ? "Nobody" : plan.contact) + " · " + plan.outcome).font(
                .headline)
              Text("Deadline " + plan.due.instant.formatted()).font(.caption)
              if let history = plan.history {
                DisclosureGroup("Receipt history") {
                  ForEach(Array(history.enumerated()), id: \.offset) { _, event in
                    Text(
                      event.at.instant.formatted() + " · " + event.status.capitalized
                        + " · deadline "
                        + event.due.instant.formatted(date: .omitted, time: .shortened)
                    )
                    .font(.caption)
                  }
                }
              }
              if ["accepted", "unknown"].contains(plan.status) {
                Button("Enter recipient’s receipt code") {
                  confirmation = plan
                  code = ""
                }
              }
              if ["armed", "muted"].contains(plan.status), store.reminder?.key != plan.id {
                Button("Cancel server deadline", role: .destructive) {
                  store.perform { try await store.cancelServer(plan) }
                }
              }
            }
          }
        }
      }
    }.missionList().navigationTitle("Check In").navigationBarTitleDisplayMode(.inline)
      .task(id: store.reminder?.id) {
        guard store.reminder != nil else { return }
        while !Task.isCancelled {
          await store.updateLocalReceipt()
          try? await Task.sleep(for: .seconds(3))
        }
      }
      .confirmationDialog(
        "Start this check-in" + (contact.isEmpty ? "" : " and text " + contact + " at red alert")
          + (sharing == "off" ? "?" : " with location shared to your Mac?"), isPresented: $authorize
      ) {
        Button("Authorize and start") { start() }
      } message: {
        if !sensorTypes.isEmpty {
          Text(
            "Report selected detections to the paired Mac immediately. Unless cancelled within 30 seconds of Mac receipt, text "
              + contact + ".")
        }
      }
      .alert(
        "Recipient receipt code",
        isPresented: Binding(get: { confirmation != nil }, set: { if !$0 { confirmation = nil } })
      ) {
        TextField("Code from contact", text: $code).textInputAutocapitalization(.never)
        Button("Confirm") {
          if let plan = confirmation { store.perform { try await store.confirm(plan, code: code) } }
        }
        Button("Cancel", role: .cancel) {}
      } message: {
        Text("Enter the code your contact shared from the message.")
      }
  }
  private func start() {
    store.perform {
      try await store.start(
        minutes: minutes, contact: contact.isEmpty ? nil : contact,
        sharing: sharing == "off" ? nil : sharing, sensorTypes: sensorTypes,
        sharePortal: sharePortal && sharing != "off")
    }
  }
  private func change(_ action: String) { store.perform { try await store.change(action) } }
}
