import CoreLocation
import Foundation

struct Geo: Codable {
  let lat, lon: Double
  var coordinate: CLLocationCoordinate2D { .init(latitude: lat, longitude: lon) }
}
struct RoadReport: Codable {
  let lat, lon: Double
  let text: String
}
struct TravelContext: Codable {
  let home: Geo?
  let coverage: String?
  let roads: [RoadReport]?
  let at: Double?
  let fresh: Bool?
}
struct Position: Codable {
  let trip, mode, place: String
  let received, observed, accuracy, confirmed: Double?
  let expires: Double
}
struct PingReply: Decodable { let position: Position? }
struct Reference: Decodable, Hashable { let title, url: String }
struct GuardReply: Decodable {
  var local: Bool?
  let available: Bool
  let text: String
  let sources: [Reference]
  let at: Double?
}
struct IncidentCategory: Decodable {
  let name: String
  let count: Int
}
struct AreaReport: Decodable {
  let available: Bool
  let source, url, window, delay, detail, latest: String
  let checked: Double
  let radius: Int
  let categories: [IncidentCategory]
}
struct WeatherSample: Decodable {
  let name, url, coverage, forecast: String
  let alerts: [String]
  let at: Double
}
struct RouteWeather: Decodable {
  let points: [WeatherSample]
  let checked: Double
}

enum PingStage: Int, CaseIterable {
  case waiting, due, overdue, red
  static func at(_ now: Date, due: Date) -> Self {
    let age = now.timeIntervalSince(due)
    if age >= 600 { return .red }
    if age >= 300 { return .overdue }
    return age >= 0 ? .due : .waiting
  }
  var title: String {
    switch self {
    case .waiting: return "Next check-in"
    case .due: return "Check in now"
    case .overdue: return "Five minutes overdue"
    case .red: return "Red alert · check-in overdue"
    }
  }
}
extension Reminder {
  var notificationIDs: [String] { [key, key + ".late", key + ".red"] }
  var sharingEnd: Date { due.addingTimeInterval(600) }
}

@MainActor
final class TripTracker: NSObject, @preconcurrency CLLocationManagerDelegate {
  let manager = CLLocationManager()
  weak var store: CompanionStore?
  private var trip: Reminder?
  private var stopTask: Task<Void, Never>?
  private var lastAttempt = Date.distantPast
  private var manual = false
  private var sending = false
  override init() {
    super.init()
    manager.delegate = self
    manager.desiredAccuracy = kCLLocationAccuracyHundredMeters
  }
  func activate(_ plan: Reminder, store: CompanionStore) {
    stop()
    guard plan.sharingEnd > Date(), plan.sharing != nil, plan.sharingActive == true else { return }
    self.store = store
    trip = plan
    stopTask = Task {
      try? await Task.sleep(for: .seconds(max(0, plan.sharingEnd.timeIntervalSinceNow)))
      if !Task.isCancelled { stop() }
    }
    if plan.sharing == "trip" { authorize() }
  }
  func confirm() {
    guard let trip, trip.sharingEnd > Date() else { return }
    manual = true
    authorize()
  }
  private func authorize() {
    if manager.authorizationStatus == .notDetermined {
      manager.requestWhenInUseAuthorization()
    } else {
      locate()
    }
  }
  func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
    if trip != nil { locate() }
  }
  private func locate() {
    guard let trip, trip.sharingEnd > Date() else {
      stop()
      return
    }
    switch manager.authorizationStatus {
    case .authorizedAlways, .authorizedWhenInUse:
      if trip.sharing == "trip" {
        manager.distanceFilter = 50
        manager.showsBackgroundLocationIndicator = true
        manager.allowsBackgroundLocationUpdates = true
        manager.startUpdatingLocation()
        if manual, let fix = manager.location {
          locationManager(manager, didUpdateLocations: [fix])
        }
      } else if manual {
        manager.requestLocation()
      }
    case .restricted, .denied:
      store?.pingStatus = "Location permission unavailable"
      stop()
    default: break
    }
  }
  func stop() {
    stopTask?.cancel()
    stopTask = nil
    manager.stopUpdatingLocation()
    trip = nil
    manual = false
    manager.allowsBackgroundLocationUpdates = false
    lastAttempt = .distantPast
  }
  func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
    store?.pingStatus = "Location unavailable · " + error.localizedDescription
  }
  func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
    guard let trip, trip.sharingEnd > Date() else {
      stop()
      return
    }
    guard let store, !sending, let fix = locations.last, fix.horizontalAccuracy >= 0,
      abs(fix.timestamp.timeIntervalSinceNow) < 110,
      manual || lastAttempt.timeIntervalSinceNow < -60
    else { return }
    let confirmed = manual
    manual = false
    lastAttempt = Date()
    sending = true
    Task {
      defer { sending = false }
      do {
        let _: PingReply = try await store.api(
          "v1/position",
          [
            "action": "ping", "id": trip.key, "lat": fix.coordinate.latitude,
            "lon": fix.coordinate.longitude, "accuracy": fix.horizontalAccuracy,
            "observed": fix.timestamp.timeIntervalSince1970, "confirmed": confirmed,
          ])
        guard self.trip?.id == trip.id else { return }
        store.pingStatus =
          (confirmed ? "I’m OK confirmed" : "Location received") + " · "
          + Date().formatted(date: .omitted, time: .standard)
          + " · ±\(Int(fix.horizontalAccuracy)) m"
      } catch {
        if self.trip?.id == trip.id {
          store.pingStatus = "Ping unconfirmed · " + error.localizedDescription
        }
      }
    }
  }
}
