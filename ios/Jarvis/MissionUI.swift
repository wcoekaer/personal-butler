import SwiftUI

struct MissionBackdrop: View {
  var body: some View {
    ZStack {
      LinearGradient(
        colors: [
          Color(red: 0.035, green: 0.075, blue: 0.13), Color(red: 0.018, green: 0.037, blue: 0.065),
        ], startPoint: .topLeading, endPoint: .bottomTrailing)
      Canvas { context, size in
        var grid = Path()
        for x in stride(from: 0, to: size.width, by: 28) {
          grid.move(to: CGPoint(x: x, y: 0))
          grid.addLine(to: CGPoint(x: x, y: size.height))
        }
        for y in stride(from: 0, to: size.height, by: 28) {
          grid.move(to: CGPoint(x: 0, y: y))
          grid.addLine(to: CGPoint(x: size.width, y: y))
        }
        context.stroke(grid, with: .color(.cyan.opacity(0.045)), lineWidth: 0.7)
      }
    }.ignoresSafeArea().accessibilityHidden(true)
  }
}

struct Instrument: View {
  let symbol: String
  var color: Color = .lagoon
  @Environment(\.accessibilityReduceMotion) private var reduceMotion
  @Environment(\.scenePhase) private var phase
  var body: some View {
    ZStack {
      Circle().fill(
        RadialGradient(
          colors: [color.opacity(0.27), color.opacity(0.06), .clear], center: .center,
          startRadius: 2, endRadius: 72))
      TimelineView(.animation(minimumInterval: 0.2, paused: reduceMotion || phase != .active)) {
        moment in
        Canvas { ctx, size in
          let r = min(size.width, size.height) / 2
          let center = CGPoint(x: size.width / 2, y: size.height / 2)
          func ring(
            _ fraction: Double, _ start: Double, _ end: Double, _ width: CGFloat, _ opacity: Double
          ) {
            var p = Path()
            p.addArc(
              center: center, radius: r * fraction, startAngle: .degrees(start),
              endAngle: .degrees(end), clockwise: false)
            ctx.stroke(
              p, with: .color(color.opacity(opacity)),
              style: StrokeStyle(lineWidth: width, lineCap: .round))
          }
          for i in 0..<48 {
            ring(
              0.91, Double(i) * 7.5, Double(i) * 7.5 + 1.9, i % 4 == 0 ? 3 : 1.4,
              i % 4 == 0 ? 0.85 : 0.35)
          }
          let drift =
            reduceMotion
            ? 0 : moment.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 90) * 4
          for i in 0..<3 {
            let a = Double(i) * 120 + drift
            ring(0.78, a, a + 78, 2.3, 0.82)
            ring(0.69, a + 82, a + 110, 1, 0.45)
          }
          ring(0.56, 0, 360, 1, 0.28)
        }
      }
      Image(systemName: symbol).resizable().scaledToFit().padding(40).foregroundStyle(color)
    }.frame(width: 132, height: 132).accessibilityHidden(true)
  }
}

struct ConsolePanel: View {
  let label, title, detail, symbol: String
  var color: Color = .lagoon
  @Environment(\.dynamicTypeSize) private var typeSize
  var body: some View {
    HStack(spacing: 4) {
      VStack(alignment: .leading, spacing: 9) {
        HStack(spacing: 6) {
          Capsule().fill(color).frame(width: 17, height: 3)
          Text(label.uppercased()).font(.caption2.monospaced().bold()).tracking(1.5)
            .foregroundStyle(color)
        }
        Text(title).font(.system(.largeTitle, design: .rounded, weight: .bold)).fixedSize(
          horizontal: false, vertical: true)
        Text(detail).font(.subheadline).foregroundStyle(Color(white: 0.81)).fixedSize(
          horizontal: false, vertical: true)
      }.frame(maxWidth: .infinity, alignment: .leading)
      if !typeSize.isAccessibilitySize { Instrument(symbol: symbol, color: color) }
    }
    .padding(.horizontal, 16).padding(.vertical, 18)
    .background(
      LinearGradient(
        colors: [
          Color(red: 0.065, green: 0.14, blue: 0.22), Color(red: 0.03, green: 0.08, blue: 0.13),
        ], startPoint: .topLeading, endPoint: .bottomTrailing)
    )
    .clipShape(RoundedRectangle(cornerRadius: 20)).overlay(
      RoundedRectangle(cornerRadius: 20).stroke(color.opacity(0.42), lineWidth: 1))
  }
}

extension View {
  func missionList() -> some View {
    scrollContentBackground(.hidden).background(MissionBackdrop())
  }
  func panelRow() -> some View {
    listRowInsets(EdgeInsets(top: 4, leading: 0, bottom: 4, trailing: 0)).listRowBackground(
      Color.clear
    ).listRowSeparator(.hidden)
  }
}

struct StagePanel: View {
  let stage: PingStage
  let interval: TimeInterval
  var body: some View {
    let seconds = Int(abs(interval))
    let color: Color = stage == .red ? .red : stage == .waiting ? .lagoon : .orange
    VStack(alignment: .leading, spacing: 12) {
      ConsolePanel(
        label: stage == .waiting ? "Check-in timer" : "Overdue timer",
        title: String(format: "%02d:%02d", seconds / 60, seconds % 60), detail: stage.title,
        symbol: "timer", color: color)
      HStack(spacing: 8) {
        ForEach([("Due", PingStage.due), ("+5 min", .overdue), ("+10 min", .red)], id: \.0) {
          name, level in
          VStack(alignment: .leading, spacing: 5) {
            Capsule().fill(stage.rawValue >= level.rawValue ? color : Color.secondary.opacity(0.3))
              .frame(height: 3)
            Text(name).font(.caption.monospaced())
          }
        }
      }.padding(.horizontal, 6)
    }.accessibilityElement(children: .combine)
  }
}

struct PublicAreaDetails: View {
  let report: AreaReport
  var body: some View {
    Text(report.source + " · " + String(report.radius) + " m").bold()
    Text(report.window)
    Text(report.delay)
    Text(report.detail).font(.caption)
    if !report.latest.isEmpty {
      Text("Latest citywide incident date " + report.latest).font(.caption)
    }
    if report.available && report.categories.isEmpty {
      Text("Zero matching mapped reports in this window.")
    }
    ForEach(report.categories, id: \.name) { LabeledContent($0.name, value: String($0.count)) }
    Text("Retrieved " + report.checked.instant.formatted()).font(.caption)
    if let u = URL(string: report.url), u.scheme == "https" {
      Link("Official data source", destination: u)
    }
  }
}

enum FieldDrill: String, CaseIterable, Identifiable {
  case timer, venue, nightlife, parking
  var id: Self { self }
  var name: String {
    switch self {
    case .timer: return "Missed check-in"
    case .venue: return "DNA Lounge briefing"
    case .nightlife: return "Nightlife arrival"
    case .parking: return "Leaving a parking lot"
    }
  }
}
struct DrillLibrary: View {
  var body: some View {
    List {
      ConsolePanel(
        label: "Practice", title: "Field drills",
        detail: "Rehearse a check-in, a venue visit or a conversation with Jarvis.", symbol: "scope"
      ).panelRow()
      NavigationLink("Practice a change of plan") { AwarenessDrills() }
      ForEach(FieldDrill.allCases) { drill in
        NavigationLink(drill.name) { FieldDrillView(drill: drill) }
      }
    }.missionList().navigationTitle("Field drills").navigationBarTitleDisplayMode(.inline)
  }
}
struct FieldDrillView: View {
  let drill: FieldDrill
  @State private var stage = PingStage.red
  static let area: AreaReport? = Bundle.main.url(forResource: "DNAExample", withExtension: "json")
    .flatMap { try? Data(contentsOf: $0) }.flatMap {
      try? JSONDecoder().decode(AreaReport.self, from: $0)
    }
  var body: some View {
    List {
      switch drill {
      case .timer:
        StagePanel(stage: stage, interval: stage == .red ? 600 : stage == .overdue ? 300 : 0)
          .panelRow()
        Section("Try a reminder stage") {
          Picker("Stage", selection: $stage) {
            Text("Due").tag(PingStage.due)
            Text("+5 min").tag(PingStage.overdue)
            Text("Red alert").tag(PingStage.red)
          }.pickerStyle(.segmented)
        }
        Section("What happens") {
          Text(
            stage == .red
              ? "The iPhone requests its final reminder. If you authorized a trusted contact and the Mac accepted the plan, Jarvis attempts one text."
              : stage == .overdue
                ? "Five minutes have passed. A second local notification requests your attention."
                : "Your check-in is due. Confirm arrival, extend the timer or cancel the plan.")
        }
        Text("Practice timer. No notification or message is sent.").font(.footnote)
      case .venue:
        ConsolePanel(
          label: "Destination drill", title: "DNA Lounge",
          detail: "375 11th Street\nSan Francisco · SoMa", symbol: "mappin.and.ellipse"
        ).panelRow()
        Section("Before the show") {
          Text(
            "Check the event’s door policy and your last ride home. Agree on a meeting point near the staffed entrance."
          )
        }
        if let report = Self.area {
          Section("Archived neighborhood report") { PublicAreaDetails(report: report) }
        }
      case .nightlife:
        ConsolePanel(
          label: "Arrival drill", title: "Inside the venue",
          detail: "A crowded room before a live show.", symbol: "door.left.hand.open"
        ).panelRow()
        if let g = Guide.all.first(where: { $0.keys.contains("club") }) {
          Section("On arrival") { ForEach(g.notice, id: \.self) { Text($0) } }
          Section("If plans change") { ForEach(g.act, id: \.self) { Text($0) } }
        }
      case .parking:
        ConsolePanel(
          label: "Guard drill", title: "Walk to the car",
          detail: "A fictional conversation from a venue entrance.", symbol: "waveform"
        ).panelRow()
        Section("You") {
          Text("It’s dark, the lot looks empty, and my car is at the far end. What should I do?")
        }
        Section("Jarvis · example reply") {
          Text(
            "You can wait by the staffed entrance while you decide. Ask whether someone on staff can walk with you, or arrange pickup at the door. Is there someone nearby you’d feel comfortable asking?"
          )
        }
        Section("Next action") {
          NavigationLink("Open Guard") { GuardView() }
          NavigationLink("Set a check-in") { CheckInView() }
        }
      }
    }.missionList().navigationTitle(drill.name).navigationBarTitleDisplayMode(.inline)
  }
}
