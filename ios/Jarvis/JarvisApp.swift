import SwiftUI
import UserNotifications

@main
struct JarvisApp: App {
  @StateObject private var store = CompanionStore()
  @StateObject private var awareness = AwarenessStore()
  @StateObject private var campus = CampusStore()
  @StateObject private var rescue = RescueSession()
  @Environment(\.scenePhase) private var phase
  @State private var schoolHelp = false
  @State private var settings = false
  @State private var selected = 0
  private let notificationDelegate = NotificationDisplay()

  init() { UNUserNotificationCenter.current().delegate = notificationDelegate }

  var body: some Scene {
    WindowGroup { dashboard }
  }

  @ViewBuilder private var screen: some View {
    if rescue.stage == .ringing || rescue.stage == .conversation {
      RescueConversation()
    } else {
      tabs
        .sheet(isPresented: $settings) { NavigationStack { SettingsView() } }
    }
  }

  private var connectedScreen: some View {
    screen
      .safeAreaInset(edge: .top, spacing: 0) {
        if campus.activeIncident, let b = campus.state?.incidents?.first(where: { $0.active }) {
          Button {
            schoolHelp = true
          } label: {
            VStack(alignment: .leading, spacing: 3) {
              Label(b.title + " · " + b.wording, systemImage: "exclamationmark.bubble.fill")
                .lineLimit(2)
              Text(
                (campus.online ? "" : "Last confirmed · ") + b.issuer + " · "
                  + b.issued.instant.formatted()
              )
              .font(.caption)
            }.frame(maxWidth: .infinity, alignment: .leading).padding(8)
          }.background(Color.surface).accessibilityHint(
            "Open exact official wording and emergency help"
          ).accessibilityIdentifier("schoolAlertBanner")
        }
      }
      .sheet(isPresented: $schoolHelp) {
        NavigationStack { SchoolEmergencyView().toolbar { Button("Done") { schoolHelp = false } } }
      }
      .onReceive(NotificationCenter.default.publisher(for: .jarvisTripImported)) { note in
        if let label = note.object as? String {
          store.destination = label
          try? Storage.remove("incoming-place")
        }
        selected = 2
      }
      .tint(.lagoon)
      .overlay(alignment: campus.activeIncident ? .bottom : .top) {
        SensorPrompt(sensors: store.sensors)
      }
      .environmentObject(store)
      .environmentObject(rescue)
      .environmentObject(campus)
      .environmentObject(awareness)
      .onChange(of: rescue.stage) { _, stage in
        store.sensors.setMicBusy(stage == .ringing || stage == .conversation)
      }
  }

  private var dashboard: some View {
    connectedScreen.alert(
      "Jarvis",
      isPresented: Binding(get: { store.error != nil }, set: { if !$0 { store.error = nil } })
    ) {
      Button("OK") { store.error = nil }
    } message: {
      Text(store.error ?? "")
    }
    .overlay {
      if phase != .active {
        Color.canvas.ignoresSafeArea().overlay(
          Image(systemName: "house.fill").foregroundStyle(.lagoon))
      }
    }
    .preferredColorScheme(.dark)
    .onChange(of: campus.quiet, initial: true) { _, quiet in
      UserDefaults.standard.set(quiet, forKey: "schoolRoutineQuiet")
      store.setSchoolQuiet(quiet)
      rescue.setQuiet(quiet)
    }
    .task(id: phase) { if phase == .active { await campus.monitor(backgroundTab: true) } }
    .task(id: phase) {
      guard phase == .active else { return }
      awareness.load()
      while !Task.isCancelled {
        await awareness.refreshReplies(using: store)
        do { try await Task.sleep(for: .seconds(5)) } catch { break }
      }
    }
    .onChange(of: phase, initial: true) { _, value in updatePhase(value) }
  }

  private func updatePhase(_ value: ScenePhase) {
    if value == .active {
      store.resume()
      if !campus.quiet { rescue.resume() }
    } else {
      store.suspend()
      if value == .background { rescue.background() } else { rescue.inactive() }
    }
  }

  private var tabs: some View {
    TabView(selection: $selected) {
      page { NowView(settings: $settings) }.tag(0).tabItem {
        Label("Now", systemImage: "house.fill")
      }
      page { JournalView() }.tag(1).tabItem {
        Label("Timeline", systemImage: "clock.arrow.circlepath")
      }
      page { CheckInView() }.tag(2).tabItem { Label("Check In", systemImage: "timer") }
      page { GuardView() }.tag(4).tabItem {
        Label("Guard", systemImage: "shield.lefthalf.filled")
      }
      page { HelpView() }.tag(3).tabItem { Label("Get Help", systemImage: "phone.fill") }
    }
  }

  private func page<Content: View>(@ViewBuilder content: () -> Content) -> some View {
    NavigationStack {
      content().toolbar {
        ToolbarItem(placement: .topBarTrailing) {
          Button {
            settings = true
          } label: {
            Image(systemName: "slider.horizontal.3")
          }.accessibilityLabel("Connection settings")
        }
      }
    }
  }
}

final class NotificationDisplay: NSObject, UNUserNotificationCenterDelegate {
  func userNotificationCenter(
    _ center: UNUserNotificationCenter, willPresent notification: UNNotification
  ) async -> UNNotificationPresentationOptions {
    if notification.request.identifier.hasPrefix("sensor.")
      || notification.request.identifier == RescueSession.notificationID
    {
      return []
    }
    let first = notification.request.identifier.components(separatedBy: ".").first ?? ""
    if UUID(uuidString: first) != nil && UserDefaults.standard.bool(forKey: "schoolRoutineQuiet") {
      return []
    }
    await MainActor.run {
      let id = notification.request.identifier
      UINotificationFeedbackGenerator().notificationOccurred(
        id.hasSuffix(".red") ? .error : .warning)
    }
    return [.banner, .list, .sound]
  }
}

extension ShapeStyle where Self == Color {
  static var lagoon: Color { Color(red: 0.42, green: 0.89, blue: 0.79) }
  static var canvas: Color { Color(red: 0.045, green: 0.085, blue: 0.10) }
  static var surface: Color { Color(red: 0.065, green: 0.115, blue: 0.165) }
}

struct SettingsView: View {
  @EnvironmentObject var store: CompanionStore
  @Environment(\.dismiss) var dismiss
  @State private var link = ""
  @State private var mirror = ""
  @State private var disconnect = false

  var body: some View {
    Form {
      Section {
        if let host = store.pairedHost {
          Label(host, systemImage: "lock.fill")
          if store.state.read_only == true { Text("View-only pairing") }
          Button("Disconnect device", role: .destructive) { disconnect = true }
        } else {
          SecureField("Private pairing link", text: $link).textContentType(.none)
            .textInputAutocapitalization(.never).autocorrectionDisabled()
          Button("Pair with Mac") {
            store.perform {
              try await store.pair(link.trimmingCharacters(in: .whitespacesAndNewlines))
              link = ""
              dismiss()
            }
          }
          .disabled(link.isEmpty || store.pending)
        }
      } header: {
        Text("Paired Mac")
      } footer: {
        Text(
          "Enable mobile in Jarvis and run “./jarvis mobile-pair iPhone” on the Mac. Paste its private link here."
        )
      }
      Section {
        if store.hasMirror { Label("Mirror configured", systemImage: "lock.icloud") }
        SecureField("Private HUD link", text: $mirror).textInputAutocapitalization(.never)
          .autocorrectionDisabled()
        Button("Save remote display") {
          store.perform {
            try store.setMirror(mirror.trimmingCharacters(in: .whitespacesAndNewlines))
            mirror = ""
          }
        }
        .disabled(mirror.isEmpty)
        if store.hasMirror {
          Button("Remove remote display", role: .destructive) {
            store.perform { try store.setMirror("") }
          }
        }
      } header: {
        Text("Encrypted remote display")
      } footer: {
        Text(
          "Away from the Mac, Jarvis can read its encrypted web snapshot. Household controls require a connection to the paired service."
        )
      }
    }.navigationTitle("Connection").toolbar { Button("Done") { dismiss() } }
      .confirmationDialog(
        store.reminder?.contact != nil
          || store.state.plans.contains(where: { $0.status == "armed" })
          ? "Disconnect this phone? Jarvis may still text your contact. Revoke the phone on the Mac to cancel its armed plans."
          : "Remove pairing and cached household data?", isPresented: $disconnect
      ) {
        Button("Disconnect", role: .destructive) { store.perform { try store.disconnect() } }
      }
  }
}
