import CoreLocation
import MapKit
import SwiftUI

struct HelpView: View {
  @EnvironmentObject var store: CompanionStore
  @Environment(\.openURL) var openURL
  @State private var phone = Secrets.get("help-contact") ?? ""
  @State private var emergency = Secrets.get("emergency-number") ?? ""
  @State private var message = ""
  @State private var edit = false
  @State private var pin = false
  var body: some View {
    List {
      ConsolePanel(
        label: "Direct contact", title: "Get help",
        detail: "Choose a person to call or share a location.", symbol: "phone.fill"
      ).panelRow()
      NavigationLink {
        CampusView()
      } label: {
        Label("Get help here", systemImage: "building.2.fill")
      }
      NavigationLink("One step at a time") { OneStepView() }
      NavigationLink("School emergency help") { SchoolEmergencyView() }
      NavigationLink("Oracle Radio") { OracleRadioView() }
      NavigationLink("Rescue call") { RescueCallView() }
      NavigationLink("Help me leave") { LeaveView() }
      NavigationLink("Choose a safe contact today") { ContactChoiceView() }
      Section {
        if emergency.isEmpty {
          Button {
            launch("tel", "911")
          } label: {
            Label("Call 911 (United States)", systemImage: "phone.fill")
          }.tint(.orange)
        } else {
          Button {
            launch("tel", emergency)
          } label: {
            Label("Call " + emergency, systemImage: "phone.fill")
          }.tint(.orange)
        }
        TimelineView(.periodic(from: .now, by: 1)) { tick in
          let target = store.directNumber(at: tick.date)
          if !target.isEmpty {
            Text(DailyContact.label(target))
            Button {
              if target == store.directNumber() { launch("tel", target) }
            } label: {
              Label("Call chosen contact", systemImage: "person.crop.circle")
            }
            Button {
              if target == store.directNumber() { launch("sms", target) }
            } label: {
              Label("Open message to contact", systemImage: "message")
            }
          }
        }
        Button("Edit contact numbers") { edit = true }
      } header: {
        Text("Call for help")
      } footer: {
        Text("Calls and messages use the iPhone’s native apps. You confirm the action there.")
      }
      Section {
        Button {
          pin = true
        } label: {
          Label("Choose a location to share", systemImage: "mappin.and.ellipse")
        }
      }
      if !message.isEmpty { Text(message).font(.footnote).accessibilityLabel(message) }
    }.missionList().navigationTitle("Get Help").navigationBarTitleDisplayMode(.inline)
      .sheet(isPresented: $edit) {
        NavigationStack { PhoneSettings(phone: $phone, emergency: $emergency) }
      }
      .sheet(isPresented: $pin) { NavigationStack { ShareLocationView() } }
  }
  private func launch(_ scheme: String, _ number: String) {
    guard let url = URL(string: scheme + ":" + number) else { return }
    openURL(url) { ok in
      message =
        ok
        ? "Opened the " + (scheme == "tel" ? "phone" : "message") + " request."
        : "This device could not open the request."
    }
  }
}

struct PhoneSettings: View {
  @Binding var phone: String
  @Binding var emergency: String
  @State private var chosen = ""
  @State private var local = ""
  @State private var error = ""
  @Environment(\.dismiss) var dismiss
  var body: some View {
    Form {
      TextField("Trusted phone number", text: $chosen).keyboardType(.phonePad)
      TextField("Local emergency number", text: $local).keyboardType(.phonePad)
      if !error.isEmpty { Text(error) }
    }.navigationTitle("Contact numbers").onAppear {
      chosen = phone
      local = emergency
    }
    .toolbar {
      Button("Save") {
        let c = chosen.filter { !$0.isWhitespace }
        let e = local.filter { !$0.isWhitespace }
        guard
          [c, e].allSatisfy({
            $0.isEmpty || $0.range(of: "^\\+?[0-9]{2,15}$", options: .regularExpression) != nil
          })
        else {
          error = "Use a phone number with digits and an optional initial +."
          return
        }
        do {
          try Secrets.set("help-contact", c)
          try Secrets.set("emergency-number", e)
          phone = c
          emergency = e
          dismiss()
        } catch { self.error = error.localizedDescription }
      }
    }
  }
}

final class OneTimeLocation: NSObject, ObservableObject, CLLocationManagerDelegate {
  private let manager = CLLocationManager()
  @Published var fix: CLLocation?
  @Published var issue: String?
  private var requested = false
  override init() {
    super.init()
    manager.delegate = self
  }
  func request() {
    requested = true
    if manager.authorizationStatus == .notDetermined {
      manager.requestWhenInUseAuthorization()
    } else {
      locate()
    }
  }
  func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
    if requested { locate() }
  }
  private func locate() {
    switch manager.authorizationStatus {
    case .authorizedWhenInUse, .authorizedAlways: manager.requestLocation()
    case .denied, .restricted:
      issue = "Location unavailable. Choose a pin on the map."
      requested = false
    default: break
    }
  }
  func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
    requested = false
    fix = locations.last
  }
  func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
    requested = false
    issue = error.localizedDescription
  }
}

struct ShareLocationView: View {
  @StateObject private var locator = OneTimeLocation()
  @State private var camera: MapCameraPosition = .automatic
  @State private var coordinate: CLLocationCoordinate2D?
  @State private var accuracy: String?
  @Environment(\.dismiss) var dismiss
  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      MapReader { proxy in
        Map(position: $camera) {
          if let coordinate { Marker("Selected pin", coordinate: coordinate) }
        }.onTapGesture { point in
          coordinate = proxy.convert(point, from: .local)
          accuracy = nil
        }
      }
      VStack(alignment: .leading, spacing: 12) {
        Text("Tap the map to choose a pin.").font(.subheadline)
        Button("Use current location once") { locator.request() }
        if let issue = locator.issue { Text(issue).font(.caption) }
        if let c = coordinate {
          let coords = String(
            format: "%.5f,%.5f", locale: Locale(identifier: "en_US_POSIX"), c.latitude, c.longitude)
          Text(accuracy ?? "Selected pin · " + coords).font(.caption)
          if let url = URL(string: "https://maps.apple.com/?ll=" + coords) {
            ShareLink(item: url) { Label("Share this pin", systemImage: "square.and.arrow.up") }
          }
        }
      }.padding()
    }.navigationTitle("Choose location").toolbar { Button("Done") { dismiss() } }
      .onReceive(locator.$fix) { fix in
        guard let fix else { return }
        coordinate = fix.coordinate
        camera = .region(
          MKCoordinateRegion(
            center: fix.coordinate, latitudinalMeters: 1500, longitudinalMeters: 1500))
        accuracy = "Location fix · ±\(Int(fix.horizontalAccuracy)) m · " + fix.timestamp.formatted()
      }
  }
}
