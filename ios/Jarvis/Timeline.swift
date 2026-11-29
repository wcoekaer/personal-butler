import SwiftUI

struct IncidentView: View {
  let incident: Incident
  @EnvironmentObject var store: CompanionStore
  var body: some View {
    let current = store.snapshot?.incidents.first(where: { $0.id == incident.id }) ?? incident
    List {
      Section {
        LabeledContent("Status", value: current.resolved ? "Resolved" : "Open")
        LabeledContent("First observed", value: current.started.instant.formatted())
        LabeledContent("Last change", value: current.updated.instant.formatted())
      }
      Section("Evidence") {
        ForEach(Array(current.entries.enumerated()), id: \.offset) { _, e in
          VStack(alignment: .leading, spacing: 6) {
            Text(e.at.instant.formatted()).font(.caption).foregroundStyle(.secondary)
            Text(e.text)
            Text(e.kind.capitalized + " · " + e.source).font(.caption).foregroundStyle(.lagoon)
          }.padding(.vertical, 4)
        }
      }
    }.navigationTitle(current.title)
  }
}

struct JournalView: View {
  @EnvironmentObject var store: CompanionStore
  @State private var mode = 0
  @State private var editor: Note?
  @State private var exporting = false
  var body: some View {
    List {
      ConsolePanel(
        label: "Event history", title: "Timeline",
        detail: "Review household evidence or your private notes.", symbol: "clock.arrow.circlepath"
      ).panelRow()
      Picker("Timeline", selection: $mode) {
        Text("Household").tag(0)
        Text("Private notes").tag(1)
      }.pickerStyle(.segmented)
      if mode == 0 {
        if (store.snapshot?.incidents ?? []).isEmpty {
          ContentUnavailableView(
            "No household incidents", systemImage: "clock",
            description: Text("Incidents recorded on your Mac appear here after connecting."))
        }
        ForEach(store.snapshot?.incidents ?? []) { i in
          NavigationLink {
            IncidentView(incident: i)
          } label: {
            VStack(alignment: .leading, spacing: 6) {
              Text(i.title).font(.headline)
              Text((i.resolved ? "Resolved" : "Open") + " · " + i.updated.instant.formatted()).font(
                .caption
              ).foregroundStyle(.secondary)
            }
          }
        }
      } else {
        Section {
          NavigationLink("Review repeated encounters") { EncounterReviewsView() }
          Button {
            editor = Note(
              text: "", expires: Calendar.current.date(byAdding: .day, value: 7, to: .now))
          } label: {
            Label("Add private note", systemImage: "square.and.pencil")
          }
          ForEach(store.notes.sorted { $0.at > $1.at }) { n in
            Button {
              editor = n
            } label: {
              VStack(alignment: .leading, spacing: 6) {
                Text(n.text).lineLimit(3).foregroundStyle(.primary)
                Text(n.at.formatted()).font(.caption).foregroundStyle(.secondary)
              }
            }
          }.onDelete { offsets in
            let sorted = store.notes.sorted { $0.at > $1.at }
            let ids = Set(offsets.map { sorted[$0].id })
            store.perform { try store.replaceNotes(store.notes.filter { !ids.contains($0.id) }) }
          }
          if !store.notes.isEmpty { Button("Select entries to share") { exporting = true } }
        } footer: {
          Text("Notes stay on this iPhone. You choose which entries to export.")
        }
      }
    }.missionList().navigationTitle("Timeline").navigationBarTitleDisplayMode(.inline)
      .sheet(item: $editor) { n in NavigationStack { NoteEditor(note: n) } }
      .sheet(isPresented: $exporting) { NavigationStack { NoteExport() } }
  }
}

struct NoteEditor: View {
  @EnvironmentObject var store: CompanionStore
  @Environment(\.dismiss) var dismiss
  @State var note: Note
  var body: some View {
    Form {
      Section("What happened?") {
        TextEditor(text: $note.text).frame(minHeight: 140).accessibilityLabel("Observation")
        DatePicker("Observed", selection: $note.at, in: ...Date.now)
        Picker("Channel", selection: $note.channel) {
          Text("Unspecified").tag(nil as String?)
          ForEach(["In person", "Phone", "Message", "Online", "Other"], id: \.self) {
            Text($0).tag(Optional($0))
          }
        }
        .accessibilityIdentifier("observationChannel")
        Picker("Proximity", selection: $note.proximity) {
          Text("Unspecified").tag(nil as String?)
          ForEach(["Remote", "In the same place", "Approached me", "Other"], id: \.self) {
            Text($0).tag(Optional($0))
          }
        }
      }
      Section("Retention") {
        Toggle(
          "Delete automatically",
          isOn: Binding(
            get: { note.expires != nil },
            set: { note.expires = $0 ? Date.now.addingTimeInterval(7 * 86400) : nil }))
        if note.expires != nil {
          DatePicker(
            "Delete after",
            selection: Binding(get: { note.expires ?? .now }, set: { note.expires = $0 }),
            in: Date.now..., displayedComponents: .date)
        }
      }
    }.navigationTitle("Private note")
      .toolbar {
        ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
        ToolbarItem(placement: .confirmationAction) {
          Button("Save") {
            do {
              try store.replaceNotes(store.notes.filter { $0.id != note.id } + [note])
              dismiss()
            } catch { store.error = error.localizedDescription }
          }.disabled(note.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
      }
  }
}

struct NoteExport: View {
  @EnvironmentObject var store: CompanionStore
  @Environment(\.dismiss) var dismiss
  @State private var selected = Set<UUID>()
  var body: some View {
    let rows = store.notes.filter { selected.contains($0.id) }.sorted { $0.at < $1.at }
    let content = rows.map { $0.at.formatted() + " · User report\n" + $0.text }.joined(
      separator: "\n\n")
    List {
      Section("Include in export") {
        ForEach(store.notes) { n in
          Button {
            if selected.contains(n.id) { selected.remove(n.id) } else { selected.insert(n.id) }
          } label: {
            Label(n.text, systemImage: selected.contains(n.id) ? "checkmark.circle.fill" : "circle")
              .lineLimit(2)
          }
        }
      }
      if !rows.isEmpty {
        Section("Preview") {
          Text(content)
          ShareLink(item: content) {
            Label("Share selected entries", systemImage: "square.and.arrow.up")
          }
        }
      }
    }.navigationTitle("Export notes").toolbar { Button("Done") { dismiss() } }
  }
}
