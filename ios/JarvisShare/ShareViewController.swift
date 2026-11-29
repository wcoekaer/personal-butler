import MapKit
import SwiftUI
import UIKit
import UniformTypeIdentifiers

final class ShareViewController: UIViewController {
  override func viewDidLoad() {
    super.viewDidLoad()
    let content = UIHostingController(rootView: ImportPanel(context: extensionContext))
    addChild(content)
    view.addSubview(content.view)
    content.view.frame = view.bounds
    content.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
    content.didMove(toParent: self)
  }
}
private struct ImportPanel: View {
  let context: NSExtensionContext?
  @State var place = ""
  @State var status = "Reading shared place…"
  var body: some View {
    NavigationStack {
      Form {
        Section("Destination") {
          TextField("Place and city", text: $place)
          Text(status).font(.footnote)
        }
        Button("Add to Jarvis") {
          do {
            try SharedPlace.save(place)
            context?.completeRequest(returningItems: [])
          } catch { status = "App group unavailable. Check signing for the app and extension." }
        }.disabled(place.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
      }.navigationTitle("Prepare a trip").toolbar {
        Button("Cancel") { context?.completeRequest(returningItems: []) }
      }
    }
    .task { await load() }
  }
  private func load() async {
    let providers = (context?.inputItems as? [NSExtensionItem] ?? []).flatMap {
      $0.attachments ?? []
    }
    for p in providers {
      if p.canLoadObject(ofClass: MKMapItem.self) {
        let item: MKMapItem? = await withCheckedContinuation { continuation in
          _ = p.loadObject(ofClass: MKMapItem.self) { obj, _ in
            continuation.resume(returning: obj as? MKMapItem)
          }
        }
        if let item {
          place = SharedPlace.name(item)
          break
        }
      }
      if p.hasItemConformingToTypeIdentifier(UTType.url.identifier),
        let url = try? await p.loadItem(forTypeIdentifier: UTType.url.identifier) as? URL,
        let label = SharedPlace.fromMapURL(url)
      {
        place = label
        break
      }
      if let text = try? await p.loadItem(forTypeIdentifier: UTType.plainText.identifier)
        as? String, !text.hasPrefix("http")
      {
        place = String(text.prefix(220))
        break
      }
    }
    status =
      place.isEmpty
      ? "This item did not include a readable destination. Enter the place or share its place card."
      : "Open Jarvis to review your trip and choose check-in options."
  }
}
