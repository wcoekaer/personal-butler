import Foundation

struct Evidence: Codable, Hashable {
  let at: Double
  let source, kind, text: String
}

struct Incident: Codable, Identifiable, Hashable {
  let id, title: String
  let started, updated: Double
  let resolved: Bool
  let entries: [Evidence]
}

struct Source: Codable, Hashable {
  let name, state: String
  let at: Double?
}

struct Contact: Codable, Hashable {
  let name, masked: String
}

struct PlanEvent: Codable {
  let at, due: Double
  let status: String
}

struct Plan: Codable, Identifiable {
  var recipient_revision: Int?
  var sensors: [String]?
  let history: [PlanEvent]?
  let id, contact, status: String
  let due, updated: Double

  var outcome: String {
    switch status {
    case "armed": return "Accepted by Jarvis"
    case "muted": return "Contact texts paused"
    case "sending": return "Submitting to SMS provider"
    case "accepted": return "Accepted by SMS provider"
    case "acknowledged": return "Recipient code confirmed"
    case "unknown": return "Submission outcome unknown"
    case "failed": return "Message submission failed"
    case "expired": return "Expired before submission"
    default: return status.capitalized
    }
  }
}

struct Condition: Codable { let key, name, status: String }
struct Announcement: Codable, Identifiable {
  let id, name: String
  let at: Double
}
struct Command: Codable, Identifiable {
  let id, action, status: String
  let error: String?
}

struct DeviceState: Codable {
  var pickup_replies: Bool?
  var recipient_capable: Bool?
  var portal_capable: Bool?
  var sensor_capable: Bool?
  var sensor_alerts: [SensorReceipt]?
  var travel: TravelContext?
  var position: Position?
  var read_only: Bool?
  var plans: [Plan] = []
  var contacts: [Contact] = []
  var conditions: [Condition] = []
  var announcements: [Announcement] = []
  var commands: [Command] = []
}

struct Note: Codable, Identifiable, Equatable {
  var id = UUID()
  var at = Date()
  var text: String
  var expires: Date?
  var channel: String?
  var proximity: String?
  var reviews: [ReviewLink]?
}

struct Reminder: Codable, Identifiable {
  var sensors: [String]?
  var id = UUID()
  var due: Date
  var contact: String?
  var backup: String?
  var sharingActive: Bool?
  var place: String?
  var sharing: String?
  var key: String { id.uuidString.lowercased() }
}

struct HouseholdCard: Identifiable {
  let id, title, icon: String
  let rows: [String]
  let sources: [Source]
}

struct Snapshot {
  let generated: Date
  let assistant: String
  let location: String
  let incidents: [Incident]
  let cards: [HouseholdCard]
  let charge: Double?
  let quiet: Bool
  let briefing: String?
  let alerts: [String]
  let attention: [String]

  init(_ data: Data) throws {
    struct Envelope: Decodable {
      let assistant: String?
      let generated_at: Double?
      let generated: String
      let incidents: [Incident]?
      let coverage: [String: [Source]]?
      let location: String?
    }
    let header = try JSONDecoder().decode(Envelope.self, from: data)
    let date = DateFormatter()
    date.locale = Locale(identifier: "en_US_POSIX")
    date.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
    guard
      let at = header.generated_at.map(Date.init(timeIntervalSince1970:))
        ?? date.date(from: header.generated),
      let json = try JSONSerialization.jsonObject(with: data) as? [String: Any]
    else {
      throw ClientError("Invalid Jarvis snapshot date")
    }
    generated = at
    assistant = header.assistant ?? "Jarvis"
    location = header.location ?? ""
    incidents = header.incidents ?? []
    typealias Object = [String: Any]
    func object(_ key: String) -> Object { json[key] as? Object ?? [:] }
    func fields(_ obj: Object, _ spec: [(String, String, String)]) -> [String] {
      spec.compactMap { key, name, unit in
        guard let v = obj[key], !(v is NSNull) else { return nil }
        return "\(name)  \(v)\(unit)"
      }
    }
    func entries(_ obj: Object, _ key: String, _ keys: [String]) -> [String] {
      (obj[key] as? [Object] ?? []).map { item in
        keys.compactMap { item[$0] }.filter { !($0 is NSNull) }.map { String(describing: $0) }
          .joined(separator: " · ")
      }.filter { !$0.isEmpty }
    }
    let energy = object("energy")
    let weather = object("weather")
    let security = object("security")
    let air = object("airspace")
    let network = object("network")
    let hazards = object("hazards")
    let traffic = object("traffic")
    let voice = object("voice")
    let rf = object("rf")
    charge = energy["soc"] as? Double
    quiet = voice["quiet"] as? Bool ?? false
    briefing = (voice["last_briefing"] as? Object)?["text"] as? String
    alerts = entries(voice, "alerts", ["at", "text"])
    attention =
      (security["safety"] as? [String] ?? [])
      + entries(security, "alarms", ["what", "device"])
      + entries(weather, "alerts", ["event", "severity"])
    var result: [HouseholdCard] = []
    func card(
      _ id: String, _ title: String, _ icon: String, _ rows: [String], sources: String? = nil
    ) {
      result.append(
        HouseholdCard(
          id: id, title: title, icon: icon, rows: rows,
          sources: header.coverage?[sources ?? id] ?? []))
    }
    card(
      "energy", "Power", "bolt.fill",
      fields(
        energy,
        [
          ("soc", "Battery", "%"), ("solar_kw", "Solar", " kW"), ("house_kw", "House", " kW"),
          ("battery_kw", "Battery flow", " kW"), ("remaining_kwh", "Remaining", " kWh"),
          ("runway_h", "Estimated runway", " h"),
        ])
        + fields(object("portable"), [("soc", "Portable battery", "%")]))
    card(
      "weather", "Atmosphere", "cloud.sun",
      fields(
        weather,
        [("temp", "Temperature", "°F"), ("humidity", "Humidity", "%"), ("wind", "Wind", " mph")])
        + fields(
          weather["aqi"] as? Object ?? [:],
          [("value", "Air quality index", ""), ("band", "Air quality", "")])
        + entries(weather, "alerts", ["event", "severity"])
        + entries(weather, "forecast", ["name", "short", "temp"]))
    card(
      "security", "Perimeter", "door.left.hand.closed",
      (security["safety"] as? [String] ?? [])
        + entries(security, "alarms", ["at", "what", "device"])
        + entries(security, "locks", ["name", "state"])
        + (security["open"] as? [String] ?? []).map { "Open · " + $0 }
        + entries(security, "detections", ["at", "camera", "types"]))
    card(
      "airspace", "Airspace", "airplane",
      fields(air, [("sensor", "Remote ID", "")])
        + entries(air, "drones", ["at", "model", "distance"])
        + entries(air, "aircraft", ["at", "what", "agl"]) + entries(air, "tfrs", ["type", "miles"])
        + fields(rf, [("tracks", "RF emitters", "")]))
    card(
      "outside", "Regional reports", "globe.americas",
      entries(hazards, "notices", ["label", "value"])
        + entries(hazards, "fires", ["name", "miles", "dir"])
        + entries(hazards, "quakes", ["place", "mag", "dir"]))
    card(
      "traffic", "Roads near home", "road.lanes",
      entries(traffic, "closures", ["text", "severity"])
        + entries(traffic, "accidents", ["text", "severity"])
        + fields(traffic, [("updated", "Updated", ""), ("credit", "Source", "")]),
      sources: "outside")
    let cars = json["vehicles"] as? [Object] ?? []
    card(
      "vehicles", "Vehicles", "car",
      cars.flatMap { car in
        let name = car["name"] as? String ?? "Vehicle"
        return fields(
          car,
          [
            ("battery", name + " charge", "%"), ("range", name + " range", " mi"),
            ("charging", name, ""), ("status", name, ""),
          ])
      })
    card(
      "network", "Network", "wifi",
      fields(
        network,
        [("internet", "Internet", ""), ("loss", "Packet loss", "%"), ("rtt_ms", "Latency", " ms")])
        + entries(network, "wan", ["label", "state"])
        + (network["feeds_down"] as? [String] ?? []).map { "Feed offline · " + $0 })
    cards = result
  }
}

struct ClientError: LocalizedError {
  let message: String
  let statusCode: Int?
  init(_ message: String, statusCode: Int? = nil) {
    self.message = message
    self.statusCode = statusCode
  }
  var errorDescription: String? { message }
}

extension Double {
  var instant: Date { Date(timeIntervalSince1970: self) }
}
