import AppIntents
import MapKit
import SwiftUI

extension Notification.Name {
  static let jarvisTripImported = Notification.Name("jarvisTripImported")
}
struct ImportDestinationIntent: AppIntent {
  static var title: LocalizedStringResource = "Prepare a Jarvis trip"
  static var description = IntentDescription(
    "Use a shared Maps location to prepare a trip for review.")
  static var openAppWhenRun = true
  @Parameter(title: "Destination") var destination: CLPlacemark
  @MainActor func perform() async throws -> some IntentResult {
    let parts = [
      destination.name, destination.thoroughfare, destination.locality,
      destination.administrativeArea,
    ].compactMap { $0 }
    guard !parts.isEmpty || destination.location != nil else {
      throw ClientError("A place is required")
    }
    let label =
      parts.isEmpty
      ? "\(destination.location!.coordinate.latitude), \(destination.location!.coordinate.longitude)"
      : parts.joined(separator: ", ")
    try Storage.save(label, "incoming-place")
    NotificationCenter.default.post(name: .jarvisTripImported, object: label)
    return .result()
  }
}
struct Guide: Decodable, Identifiable {
  let name: String
  let keys, before, notice, act: [String]
  var id: String { name }
  static let all: [Guide] =
    (Bundle.main.url(forResource: "SafetyGuides", withExtension: "json").flatMap {
      try? Data(contentsOf: $0)
    }.flatMap { try? JSONDecoder().decode([Guide].self, from: $0) }) ?? []
}
struct GuideView: View {
  let guide: Guide
  var body: some View {
    List {
      ForEach(["Before you go", "When you arrive", "If something changes"], id: \.self) { stage in
        Section(stage) {
          ForEach(
            stage == "Before you go"
              ? guide.before : stage == "When you arrive" ? guide.notice : guide.act, id: \.self
          ) { Text($0) }
        }
      }
      Section("Sources and approach") {
        Text(
          "Original Jarvis checklist. De Becker’s public teaching informs the emphasis on intuition and boundaries."
        ).font(.footnote)
        Link("The Gift of Fear Master Class", destination: URL(string: "https://giftoffear.com/")!)
        if guide.keys.contains("venue") || guide.keys.contains("club") {
          Link(
            "Finding exits · NFPA",
            destination: URL(
              string:
                "https://www.nfpa.org/education-and-research/building-and-life-safety/nightclubs-assembly-occupancies"
            )!)
        }
        if guide.name.contains("Nightlife") {
          Link(
            "Spiking response · Metropolitan Police",
            destination: URL(
              string:
                "https://www.met.police.uk/advice/advice-and-information/spiking-advice/spiking/what-to-do-if-someone-has-spiked-you/"
            )!)
        }
      }
    }.missionList().navigationTitle(guide.name)
  }
}

struct JourneyView: View {
  @EnvironmentObject private var awareness: AwarenessStore
  @EnvironmentObject var store: CompanionStore
  @State private var matches: [MKMapItem] = []
  @State private var chosen: MKMapItem?
  @State private var departure = Date()
  @State private var route: MKRoute?
  @State private var weather: RouteWeather?
  @State private var crime: AreaReport?
  @State private var brief: GuardReply?
  @State private var status = ""
  @State private var busy = false
  @State private var generation = UUID()
  private func reset() {
    chosen = nil
    matches = []
    route = nil
    weather = nil
    crime = nil
    brief = nil
    status = ""
    store.sharedBrief = ""
    generation = UUID()
    busy = false
  }
  var body: some View {
    Form {
      ConsolePanel(
        label: "Departure briefing", title: "Journey", detail: "Prepare your route and arrival.",
        symbol: "location.north.line.fill"
      ).panelRow()
      NavigationLink(awareness.state.visit == nil ? "I’ve arrived" : "Open my arrival plan") {
        ArrivalView(suggestedName: chosen?.name ?? store.destination)
      }
      if awareness.arrivalHeld {
        Button("I’ve stopped") { awareness.resumeArrival() }
      }
      Section("Going to") {
        TextField("Venue or address and city", text: $store.destination).onChange(
          of: store.destination
        ) { _, _ in reset() }
        Button("Find destination") {
          run {
            let q = MKLocalSearch.Request()
            q.naturalLanguageQuery = store.destination.replacingOccurrences(
              of: "^(?:i am going to|i’m going to|I'm going to|going to)\\s+", with: "",
              options: [.regularExpression, .caseInsensitive])
            let search = store.destination
            let result = try await MKLocalSearch(request: q).start()
            if search == store.destination {
              matches = Array(result.mapItems.prefix(6))
              status = matches.isEmpty ? "No matching places. Add a city or address." : ""
            }
          }
        }
        ForEach(Array(matches.enumerated()), id: \.offset) { _, p in
          Button {
            chosen = p
            weather = nil
            route = nil
            crime = nil
            brief = nil
            generation = UUID()
          } label: {
            VStack(alignment: .leading) {
              Text(p.name ?? "Place")
              Text(p.placemark.title ?? "").font(.caption)
            }
          }
        }
      }
      if let chosen {
        Section(chosen.name ?? "Destination") {
          Text(chosen.placemark.title ?? "").font(.caption)
          DatePicker("Departure", selection: $departure, in: Date.now.addingTimeInterval(-120)...)
            .onChange(of: departure) { _, _ in
              generation = UUID()
              route = nil
              weather = nil
              brief = nil
              busy = false
            }
          Button("Brief me on this place") { run { try await research(chosen) } }
          Text(
            "Sends the selected place and visit time to Jarvis’s web-search provider, and the destination point to the supported public incident dataset."
          ).font(.footnote)
          Button("Check route from home") { run { try await routing(chosen) } }
          Text(
            "Apple Maps calculates the route. Jarvis checks existing road reports and sends three route points to the US National Weather Service."
          ).font(.footnote)
          Button("Directions in Apple Maps") {
            chosen.openInMaps(launchOptions: [
              MKLaunchOptionsDirectionsModeKey: MKLaunchOptionsDirectionsModeDriving
            ])
          }
        }
      }
      if busy { ProgressView("Checking sources…") }
      if !status.isEmpty { Text(status).font(.footnote) }
      if let route {
        Section("Home to destination · Apple Maps") {
          Text(
            "\(Int(route.distance/1609.344)) mi · estimated \(Int(route.expectedTravelTime/60)) min"
          )
          Text(
            "Estimated arrival "
              + departure.addingTimeInterval(route.expectedTravelTime).formatted())
          ForEach(route.advisoryNotices, id: \.self) { Text($0) }
          let travel = store.state.travel
          Text(
            (travel?.coverage ?? "Road coverage unknown")
              + (travel?.at.map { " · " + $0.instant.formatted() } ?? "")
          ).font(.caption)
          let near = (travel?.roads ?? []).filter { Self.near($0, route.polyline) }
          if travel?.fresh != true {
            Text("Road reports stale or unavailable")
          } else if near.isEmpty {
            Text("No mapped reports within 500 m of this route in the feed’s coverage.")
          } else {
            ForEach(Array(near.prefix(20).enumerated()), id: \.offset) { Text($0.element.text) }
          }
        }
      }
      if let weather {
        Section("Weather along the route") {
          Text("Checked " + weather.checked.instant.formatted()).font(.caption)
          ForEach(weather.points, id: \.name) { p in
            VStack(alignment: .leading) {
              Text(p.name + " · " + p.at.instant.formatted()).bold()
              Text(p.forecast)
              Text(p.coverage).font(.caption)
              ForEach(p.alerts, id: \.self) { Text($0) }
              if let u = URL(string: p.url) { Link("NWS source", destination: u) }
            }
          }
        }
      }
      if let crime {
        Section("Reported incidents near destination") {
          PublicAreaDetails(report: crime)
        }
      }
      if let brief {
        Section("Venue and neighborhood") {
          Text(.init(brief.text))
          ForEach(brief.sources, id: \.url) { r in
            if let link = URL(string: r.url) { Link(r.title, destination: link) }
          }
        }
      }
      if !awareness.arrivalHeld {
        Section("Arrival reminders") {
          Button("Remind me when I stop") {
            if awareness.state.visit != nil {
              awareness.deferArrival(true)
            } else {
              awareness.holdUpcoming(chosen?.name ?? store.destination)
            }
          }
          Text(
            "Locate a marked exit and an alternative. Pick a meeting point and identify someone on staff you could approach."
          )
          if let venue = chosen?.name?.lowercased(),
            let guide = Guide.all.first(where: { g in g.keys.contains(where: { venue.contains($0) })
            }
            )
          {
            ForEach(guide.before + guide.notice, id: \.self) { Text($0) }
          }
        }
      }
      Section("Practical checklists") {
        ForEach(Guide.all) { g in NavigationLink(g.name) { GuideView(guide: g) } }
      }
    }.missionList().navigationTitle("Journey").navigationBarTitleDisplayMode(.inline).disabled(
      busy && chosen == nil)
  }
  private func run(_ work: @escaping () async throws -> Void) {
    guard !busy else { return }
    busy = true
    status = ""
    Task {
      defer { busy = false }
      do { try await work() } catch { status = error.localizedDescription }
    }
  }
  private func research(_ p: MKMapItem) async throws {
    let version = generation
    let text = [p.name, p.placemark.title].compactMap { $0 }.joined(separator: ", ")
    let c = p.placemark.coordinate
    async let area: AreaReport = store.api(
      "v1/incidents-near",
      [
        "city": p.placemark.locality ?? "Unknown", "region": p.placemark.administrativeArea ?? "",
        "country": p.placemark.isoCountryCode ?? "XX", "lat": c.latitude, "lon": c.longitude,
      ])
    async let answer: GuardReply = store.api(
      "v1/research",
      [
        "question": text,
        "context": "Visit " + departure.formatted()
          + ". Research neighborhood, event rules, parking hours, walking and transit options using primary sources.",
      ])
    do {
      let a = try await area
      if generation == version { crime = a }
    } catch { if generation == version { status = error.localizedDescription } }
    let b = try await answer
    if generation == version {
      brief = b
      store.sharedBrief =
        text + " · checked " + Date().formatted() + " · " + String(b.text.prefix(750))
      if let c = crime, c.available {
        store.sharedBrief +=
          " · " + c.source + " " + c.window + ": "
          + c.categories.prefix(4).map { "\($0.count) " + $0.name }.joined(separator: ", ")
      }
    }
  }
  static func near(_ report: RoadReport, _ path: MKPolyline) -> Bool {
    let p = MKMapPoint(CLLocationCoordinate2D(latitude: report.lat, longitude: report.lon))
    let line = path.points()
    guard path.pointCount > 1 else { return false }
    for i in 1..<path.pointCount {
      let a = line[i - 1]
      let b = line[i]
      let dx = b.x - a.x
      let dy = b.y - a.y
      let t = min(
        1, max(0, ((p.x - a.x) * dx + (p.y - a.y) * dy) / max(0.000001, dx * dx + dy * dy)))
      if p.distance(to: MKMapPoint(x: a.x + t * dx, y: a.y + t * dy)) <= 500 { return true }
    }
    return false
  }
  private func routing(_ p: MKMapItem) async throws {
    let version = generation
    guard let home = store.state.travel?.home else {
      throw ClientError("Connect to a Mac with a configured home location.")
    }
    let r = MKDirections.Request()
    r.source = MKMapItem(placemark: MKPlacemark(coordinate: home.coordinate))
    r.destination = p
    r.transportType = .automobile
    r.departureDate = departure
    guard let path = try await MKDirections(request: r).calculate().routes.first,
      path.polyline.pointCount > 1
    else { throw ClientError("No driving route available") }
    guard generation == version else { return }
    route = path
    let pts = path.polyline.points()
    var length = 0.0
    var midpoint = pts[0].coordinate
    for i in 1..<path.polyline.pointCount {
      let d = pts[i - 1].distance(to: pts[i])
      if length + d >= path.distance / 2 {
        let t = min(1, max(0, (path.distance / 2 - length) / max(d, 0.001)))
        midpoint =
          MKMapPoint(
            x: pts[i - 1].x + t * (pts[i].x - pts[i - 1].x),
            y: pts[i - 1].y + t * (pts[i].y - pts[i - 1].y)
          ).coordinate
        break
      }
      length += d
    }
    let points = [home.coordinate, midpoint, p.placemark.coordinate].enumerated().map { i, c in
      [
        "lat": c.latitude, "lon": c.longitude,
        "at": departure.timeIntervalSince1970 + Double(i) * path.expectedTravelTime / 2,
      ]
    }
    let result: RouteWeather = try await store.api("v1/route-weather", ["points": points])
    if generation == version { weather = result }
  }
}
