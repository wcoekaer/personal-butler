import MapKit
import SwiftUI

struct NowView: View {
  @EnvironmentObject var store: CompanionStore
  @Binding var settings: Bool
  @State private var drill = false
  private static let fixture = Bundle.main.url(forResource: "HouseholdDrill", withExtension: "json")
    .flatMap { try? Data(contentsOf: $0) }.flatMap { try? Snapshot($0) }

  var body: some View {
    ScrollView {
      VStack(alignment: .leading, spacing: 16) {
        ConsolePanel(
          label: "Personal guard", title: "Jarvis",
          detail: store.pairedHost == nil
            ? "Your personal safety console." : "Household awareness and trip support.",
          symbol: "shield.lefthalf.filled")
        HStack {
          NavigationLink {
            GuardView()
          } label: {
            Label("Ask Jarvis", systemImage: "waveform")
          }
          Spacer()
          NavigationLink {
            JourneyView()
          } label: {
            Label("Plan a trip", systemImage: "location")
          }
        }.font(.subheadline.bold()).cardSurface()
        if let snap = store.snapshot ?? (drill ? Self.fixture : nil) {
          let demo = store.snapshot == nil
          HStack {
            Label(
              demo ? "Household drill" : store.channel,
              systemImage: demo
                ? "play.square" : store.live ? "dot.radiowaves.left.and.right" : "clock"
            )
            .foregroundStyle(.lagoon)
            Spacer()
            Text(snap.generated.formatted(date: .abbreviated, time: .shortened)).foregroundStyle(
              .secondary)
          }.font(.caption)
          if !snap.location.isEmpty { Text(snap.location).font(.headline) }
          if !snap.attention.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
              Label("Reported alerts", systemImage: "exclamationmark.triangle").font(.headline)
                .foregroundStyle(.orange)
              ForEach(Array(snap.attention.enumerated()), id: \.offset) { Text($0.element) }
            }.cardSurface()
          }
          ForEach(snap.incidents.filter { !$0.resolved }) { item in
            NavigationLink {
              IncidentView(incident: item)
            } label: {
              VStack(alignment: .leading, spacing: 6) {
                Label("Open incident", systemImage: "exclamationmark.circle").foregroundStyle(
                  .orange
                ).font(.caption.bold())
                Text(item.title).font(.title3.bold())
                if let entry = item.entries.last {
                  Text(entry.text).font(.subheadline).foregroundStyle(.secondary)
                }
              }.cardSurface()
            }.buttonStyle(.plain)
          }
          if !store.changed.isEmpty && !demo {
            Text(
              "Changed since last visit · "
                + snap.cards.filter { store.changed.contains($0.id) }.map(\.title).joined(
                  separator: ", ")
            )
            .font(.subheadline).foregroundStyle(.secondary)
          }
          if let power = snap.cards.first {
            NavigationLink {
              CardDetail(card: power, snapshot: snap.generated)
            } label: {
              HStack(spacing: 20) {
                ZStack {
                  Circle().stroke(.white.opacity(0.12), lineWidth: 6)
                  Circle().trim(from: 0, to: min(1, max(0, (snap.charge ?? 0) / 100))).stroke(
                    .lagoon, style: StrokeStyle(lineWidth: 6, lineCap: .round)
                  ).rotationEffect(.degrees(-90))
                  Text(snap.charge.map { String(format: "%.0f%%", $0) } ?? "—").font(
                    .title3.monospacedDigit().bold())
                }.frame(width: 70, height: 70).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 5) {
                  Text("Home power").font(.title2.bold())
                  Text(power.rows.dropFirst().prefix(2).joined(separator: " · ")).font(.caption)
                    .foregroundStyle(.secondary)
                  CoverageLabel(sources: power.sources)
                }
                Spacer()
              }.cardSurface()
            }.buttonStyle(.plain)
          }
          LazyVGrid(columns: [GridItem(.adaptive(minimum: 145), spacing: 12)], spacing: 12) {
            ForEach(snap.cards.dropFirst()) { card in
              NavigationLink {
                CardDetail(card: card, snapshot: snap.generated)
              } label: {
                VStack(alignment: .leading, spacing: 9) {
                  Image(systemName: card.icon).foregroundStyle(.lagoon).font(.title3)
                  Text(card.title).font(.headline)
                  Text(card.rows.first ?? "No observations").font(.caption).lineLimit(2)
                  CoverageLabel(sources: card.sources)
                }.frame(maxWidth: .infinity, minHeight: 100, alignment: .topLeading).cardSurface()
              }.buttonStyle(.plain)
            }
          }
          NavigationLink {
            JourneyView()
          } label: {
            Label("Departure briefing", systemImage: "arrow.triangle.turn.up.right.diamond")
          }
          if let briefing = snap.briefing {
            DisclosureGroup("Latest briefing") { Text(briefing).font(.body) }
          }
          if !snap.alerts.isEmpty {
            DisclosureGroup("Recent alerts") {
              ForEach(Array(snap.alerts.enumerated()), id: \.offset) {
                Text($0.element).font(.subheadline).frame(maxWidth: .infinity, alignment: .leading)
              }
            }
          }
          if demo {
            Button("Close drill") { drill = false }
          } else {
            NavigationLink("Household controls") { ControlsView() }
          }
        } else {
          VStack(alignment: .leading, spacing: 13) {
            Text("Connect to your home").font(.title3.bold())
            Text(
              "Pair your Mac for live household readings. Local check-ins and situation guides are ready on this iPhone."
            ).font(.subheadline)
            Button("Connect to Jarvis") { settings = true }.buttonStyle(.borderedProminent)
            Button("Preview household drill") { drill = true }
          }.cardSurface()
        }
        NavigationLink {
          DrillLibrary()
        } label: {
          Label("Explore field drills", systemImage: "scope")
        }.cardSurface()
      }.padding()
    }.background(MissionBackdrop()).navigationTitle("Now").navigationBarTitleDisplayMode(.inline)
  }
}

extension View {
  func cardSurface() -> some View {
    padding(15).frame(maxWidth: .infinity, alignment: .leading)
      .background(Color.surface, in: RoundedRectangle(cornerRadius: 17))
      .overlay(RoundedRectangle(cornerRadius: 17).strokeBorder(.white.opacity(0.08)))
  }
}

struct CoverageLabel: View {
  let sources: [Source]
  var body: some View {
    let count = sources.filter { $0.state == "current" }.count
    VStack(alignment: .leading, spacing: 2) {
      Text(sources.isEmpty ? "Coverage unknown" : "\(count)/\(sources.count) current at snapshot")
      if let last = sources.compactMap(\.at).max() {
        Text("Latest input " + last.instant.formatted(date: .abbreviated, time: .shortened))
      }
    }
    .font(.caption2).foregroundStyle(
      count == sources.count && count > 0 ? Color.lagoon : Color.orange)
  }
}

struct CardDetail: View {
  let card: HouseholdCard, snapshot: Date
  var body: some View {
    List {
      Section("Snapshot · " + snapshot.formatted()) {
        if card.rows.isEmpty { Text("No observations in this snapshot.") }
        ForEach(Array(card.rows.enumerated()), id: \.offset) { Text($0.element) }
      }
      Section("Source coverage at snapshot time") {
        if card.sources.isEmpty { Text("Unknown") }
        ForEach(Array(card.sources.enumerated()), id: \.offset) { _, s in
          VStack(alignment: .leading) {
            Text(s.name).font(.headline)
            Text(s.state.capitalized + (s.at.map { " · " + $0.instant.formatted() } ?? "")).font(
              .caption
            ).foregroundStyle(.secondary)
          }
        }
      }
    }.navigationTitle(card.title)
  }
}

struct ControlsView: View {
  @EnvironmentObject var store: CompanionStore
  var body: some View {
    List {
      Section("Voice") {
        let quiet = store.snapshot?.quiet == true
        Button(quiet ? "End quiet mode" : "Enable quiet mode") {
          store.perform { try await store.command("quiet", ["on": !quiet]) }
        }
        ForEach(store.state.announcements) { a in
          Button(
            "Replay " + a.name + " · " + a.at.instant.formatted(date: .omitted, time: .shortened)
          ) {
            store.perform { try await store.command("replay", ["id": a.id]) }
          }
        }
      }.disabled(!store.live || store.pending || store.state.read_only == true)
      Section("Active conditions") {
        if store.state.conditions.isEmpty { Text("None recorded") }
        ForEach(store.state.conditions, id: \.key) { c in
          VStack(alignment: .leading) {
            Text(c.name)
            HStack {
              Button("Acknowledge") {
                store.perform { try await store.command("ack", ["key": c.key]) }
              }
              Button("Snooze 1 hour") {
                store.perform { try await store.command("snooze", ["key": c.key, "minutes": 60]) }
              }
            }.buttonStyle(.bordered)
          }
        }
      }.disabled(!store.live || store.pending || store.state.read_only == true)
      Section("Command receipts") {
        if store.state.commands.isEmpty { Text("No recent commands") }
        ForEach(store.state.commands) { c in LabeledContent(c.action, value: c.error ?? c.status) }
      }
    }.navigationTitle("Household controls")
  }
}
