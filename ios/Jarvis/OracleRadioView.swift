import SwiftUI

struct RadioDestination: Codable {
  var endpoint: String
  var channel: String
  var url: URL? {
    guard let u = URLComponents(string: endpoint.trimmingCharacters(in: .whitespacesAndNewlines)),
      u.scheme == "https", let host = u.host?.lowercased(), host.contains(".pss."),
      host.hasSuffix(".oci.oraclecloud.com"), ["/ui/", "/ui"].contains(u.path),
      u.user == nil, u.password == nil, u.query == nil, u.fragment == nil,
      !channel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, channel.count <= 120
    else { return nil }
    return u.url
  }
}
struct OracleRadioView: View {
  @State private var saved: RadioDestination? = try? Storage.load(
    RadioDestination.self, "oracle-radio")
  @State private var draft = RadioDestination(endpoint: "", channel: "")
  @State private var error = ""
  var body: some View {
    Form {
      if let saved, let url = saved.url {
        Section("Your radio destination") {
          LabeledContent("Intended channel", value: saved.channel)
          Text(url.host ?? "").font(.footnote)
          Link("Open Oracle Radio", destination: url)
          Text(
            "In Oracle Radio, join your subscribed channel, select it for transmission, and wait for permission to talk."
          ).font(.footnote)
        }
      }
      Section("Set up radio") {
        TextField("Instance UI endpoint", text: $draft.endpoint).textInputAutocapitalization(.never)
          .autocorrectionDisabled().keyboardType(.URL)
        TextField("Intended channel", text: $draft.channel)
        Button("Save radio destination") {
          do {
            try Storage.save(draft, "oracle-radio")
            saved = draft
            error = ""
          } catch { self.error = error.localizedDescription }
        }.disabled(draft.url == nil)
        if saved != nil {
          Button("Remove radio destination", role: .destructive) {
            do {
              try Storage.remove("oracle-radio")
              saved = nil
              draft = RadioDestination(endpoint: "", channel: "")
            } catch { self.error = error.localizedDescription }
          }
        }
        Text(
          "Use the HTTPS /ui/ endpoint from your Oracle instance. Oracle handles sign-in, subscriptions, microphone access and voice traffic."
        ).font(.footnote)
        if !error.isEmpty { Text(error) }
      }
    }.missionList().navigationTitle("Oracle Radio").onAppear { if let saved { draft = saved } }
  }
}
