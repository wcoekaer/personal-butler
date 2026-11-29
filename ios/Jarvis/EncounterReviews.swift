import SwiftUI

struct ReviewLink: Codable, Hashable, Identifiable {
  var id = UUID()
  var title: String
}

enum EncounterSummary {
  static func rows(_ notes: [Note], link: ReviewLink, at date: Date = .now) -> [Note] {
    notes.filter {
      ($0.reviews ?? []).contains { $0.id == link.id } && ($0.expires ?? .distantFuture) > date
    }
    .sorted { $0.at == $1.at ? $0.id.uuidString < $1.id.uuidString : $0.at < $1.at }
  }
  static func changes(_ rows: [Note]) -> [String] {
    guard rows.count >= 2 else { return ["Choose at least two observations to compare."] }
    let last = rows[rows.count - 1]
    let previous = rows[rows.count - 2]
    let gap = last.at.timeIntervalSince(previous.at)
    func duration(_ seconds: Double) -> String {
      if seconds < 60 { return "less than one minute" }
      let formatter = DateComponentsFormatter()
      formatter.allowedUnits = [.day, .hour, .minute]
      formatter.maximumUnitCount = 2
      formatter.unitsStyle = .full
      return formatter.string(from: seconds) ?? "an unknown interval"
    }
    var result = ["Time between the latest two observations: " + duration(gap) + "."]
    if rows.count >= 3 {
      let before = previous.at.timeIntervalSince(rows[rows.count - 3].at)
      result.append("Previous interval: " + duration(before) + ".")
    }
    for (name, a, b) in [
      ("Channel", previous.channel, last.channel),
      ("Proximity", previous.proximity, last.proximity),
    ] {
      if let a, let b {
        if a == b {
          result.append(name + " was recorded as “" + a + "” both times.")
        } else if gap > 0 {
          result.append(name + " changed from “" + a + "” to “" + b + "”.")
        } else {
          result.append(name + " differs between entries with the same timestamp.")
        }
      } else {
        result.append(name + " was unspecified in one or both entries.")
      }
    }
    return result
  }
  static func assign(_ notes: [Note], link: ReviewLink, selected: Set<UUID>) -> [Note] {
    notes.map { note in
      var result = note
      var links = (note.reviews ?? []).filter { $0.id != link.id }
      if selected.contains(note.id) { links.append(link) }
      result.reviews = links.isEmpty ? nil : links
      return result
    }
  }
}

struct EncounterReviewsView: View {
  @EnvironmentObject var store: CompanionStore
  @State private var editor: ReviewLink?
  @State private var note: Note?
  var body: some View {
    let links = Set(store.notes.flatMap { $0.reviews ?? [] }).sorted { $0.title < $1.title }
    List {
      Section {
        Text("Choose observations to compare. You decide which belong together.")
        Button("Create a private review") { editor = ReviewLink(title: "") }.disabled(
          store.notes.isEmpty)
        Button("Add an observation") {
          note = Note(text: "", expires: Calendar.current.date(byAdding: .day, value: 7, to: .now))
        }
      }
      if !links.isEmpty {
        Section("My reviews") {
          ForEach(links) { link in NavigationLink(link.title) { EncounterDetail(link: link) } }
        }
      }
    }.missionList().navigationTitle("Encounter reviews").navigationBarTitleDisplayMode(.inline)
      .sheet(item: $editor) { link in
        NavigationStack { ReviewEditor(link: link, notes: store.notes) }
      }
      .sheet(item: $note) { note in NavigationStack { NoteEditor(note: note) } }
  }
}

private struct ReviewEditor: View {
  @EnvironmentObject var store: CompanionStore
  @Environment(\.dismiss) var dismiss
  @State var link: ReviewLink
  @State var selected: Set<UUID>
  init(link: ReviewLink, notes: [Note]) {
    _link = State(initialValue: link)
    _selected = State(initialValue: Set(EncounterSummary.rows(notes, link: link).map(\.id)))
  }
  var body: some View {
    Form {
      TextField("Review name", text: $link.title)
      Section("Include only these observations") {
        ForEach(store.notes.sorted { $0.at < $1.at }) { note in
          Button {
            if selected.contains(note.id) {
              selected.remove(note.id)
            } else {
              selected.insert(note.id)
            }
          } label: {
            Label {
              VStack(alignment: .leading) {
                Text(note.text).lineLimit(2)
                Text(note.at.formatted()).font(.caption)
              }
            } icon: {
              Image(systemName: selected.contains(note.id) ? "checkmark.circle.fill" : "circle")
            }
          }.accessibilityValue(selected.contains(note.id) ? "Selected" : "Unselected")
        }
      }
    }.navigationTitle("Choose observations").toolbar {
      ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
      ToolbarItem(placement: .confirmationAction) {
        Button("Save") {
          link.title = link.title.trimmingCharacters(in: .whitespacesAndNewlines)
          do {
            try store.replaceNotes(
              EncounterSummary.assign(store.notes, link: link, selected: selected))
            dismiss()
          } catch { store.error = error.localizedDescription }
        }.disabled(
          link.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || selected.isEmpty)
      }
    }
  }
}

private struct EncounterDetail: View {
  @EnvironmentObject var store: CompanionStore
  @Environment(\.dismiss) var dismiss
  let link: ReviewLink
  @State private var edit = false
  @State private var preview = false
  @State private var unlink = false
  @State private var answer = ""
  private let question = "What practical options can I consider after these observations?"
  var body: some View {
    let rows = EncounterSummary.rows(store.notes, link: link)
    let changes = EncounterSummary.changes(rows).joined(separator: "\n")
    let chronology = rows.map { $0.at.formatted() + "\n" + $0.text }.joined(separator: "\n\n")
    List {
      Section("What changed?") {
        Text(changes)
        Text(
          "This compares the latest entries you selected. Gaps between notes can include unrecorded events."
        ).font(.footnote)
      }
      Section("Selected observations") {
        ForEach(rows) { note in
          VStack(alignment: .leading) {
            Text(note.at.formatted()).font(.caption)
            Text(note.text)
          }
        }
        Button("Edit linked observations") { edit = true }
      }
      Section("Choose what to share") {
        Button("Preview a question for Guard") { preview = true }.disabled(rows.count < 2)
        ShareLink(item: changes + "\n\n" + chronology) {
          Label("Share these changes and observations", systemImage: "square.and.arrow.up")
        }
        if !answer.isEmpty { Text(answer) }
      }
      Button("Remove review links", role: .destructive) { unlink = true }
    }.missionList().navigationTitle(
      rows.first?.reviews?.first(where: { $0.id == link.id })?.title ?? link.title
    )
    .sheet(isPresented: $edit) {
      NavigationStack {
        ReviewEditor(
          link: rows.first?.reviews?.first(where: { $0.id == link.id }) ?? link, notes: store.notes)
      }
    }
    .alert("Send this summary to Guard?", isPresented: $preview) {
      Button("Send summary") {
        store.perform {
          let reply: GuardReply = try await store.api(
            "v1/guard", ["question": question, "context": changes])
          answer = reply.text
        }
      }
      Button("Cancel", role: .cancel) {}
    } message: {
      Text(
        "Your paired Mac and its AI provider will receive this text.\n\n" + question + "\n\n"
          + changes)
    }
    .alert("Remove links and keep the original notes?", isPresented: $unlink) {
      Button("Remove links", role: .destructive) {
        do {
          try store.replaceNotes(EncounterSummary.assign(store.notes, link: link, selected: []))
          dismiss()
        } catch { store.error = error.localizedDescription }
      }
      Button("Cancel", role: .cancel) {}
    }
  }
}
