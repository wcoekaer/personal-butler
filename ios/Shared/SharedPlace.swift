import Foundation
import MapKit

enum SharedPlace {
  static func file() throws -> URL {
    guard let group = Bundle.main.object(forInfoDictionaryKey: "JarvisAppGroup") as? String,
      let root = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)
    else {
      throw CocoaError(.fileNoSuchFile)
    }
    return root.appendingPathComponent("pending-place.json")
  }
  static func save(_ text: String) throws {
    let data = try JSONEncoder().encode(String(text.prefix(220)))
    var url = try file()
    try data.write(to: url, options: [.atomic, .completeFileProtection])
    var values = URLResourceValues()
    values.isExcludedFromBackup = true
    try url.setResourceValues(values)
  }
  static func consume() -> String? {
    guard let url = try? file(), let data = try? Data(contentsOf: url),
      let text = try? JSONDecoder().decode(String.self, from: data)
    else { return nil }
    try? FileManager.default.removeItem(at: url)
    return text
  }
  static func name(_ item: MKMapItem) -> String {
    [item.name, item.placemark.title].compactMap { $0 }.joined(separator: ", ")
  }
  static func fromMapURL(_ link: URL) -> String? {
    guard let c = URLComponents(url: link, resolvingAgainstBaseURL: false), c.scheme == "https",
      ["maps.apple.com", "maps.apple"].contains(c.host?.lowercased() ?? "")
    else { return nil }
    func value(_ key: String) -> String? {
      c.queryItems?.first(where: { $0.name == key })?.value?.replacingOccurrences(
        of: "+", with: " ")
    }
    if let d = value("destination") ?? value("daddr"), !d.isEmpty { return d }
    let result = [value("name") ?? value("q"), value("address")].compactMap { $0 }.filter {
      !$0.isEmpty
    }.joined(separator: ", ")
    if !result.isEmpty { return result }
    return value("coordinate") ?? value("ll")
  }
}
