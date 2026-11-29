import CryptoKit
import Foundation
import Security

enum Storage {
  static func url(_ name: String) throws -> URL {
    var dir = try FileManager.default.url(
      for: .applicationSupportDirectory, in: .userDomainMask,
      appropriateFor: nil, create: true
    ).appendingPathComponent("Jarvis", isDirectory: true)
    try FileManager.default.createDirectory(
      at: dir, withIntermediateDirectories: true,
      attributes: [.protectionKey: FileProtectionType.complete])
    var values = URLResourceValues()
    values.isExcludedFromBackup = true
    try dir.setResourceValues(values)
    return dir.appendingPathComponent(name)
  }
  static func write(_ data: Data, _ name: String) throws {
    try data.write(to: url(name), options: [.atomic, .completeFileProtection])
  }
  static func read(_ name: String) throws -> Data? {
    let path = try url(name)
    guard FileManager.default.fileExists(atPath: path.path) else { return nil }
    return try Data(contentsOf: path)
  }
  static func save<T: Encodable>(_ value: T, _ name: String) throws {
    try write(JSONEncoder().encode(value), name)
  }
  static func load<T: Decodable>(_ type: T.Type, _ name: String) throws -> T? {
    try read(name).map { try JSONDecoder().decode(type, from: $0) }
  }
  static func remove(_ name: String) throws {
    let path = try url(name)
    if FileManager.default.fileExists(atPath: path.path) {
      try FileManager.default.removeItem(at: path)
    }
  }
}

enum Secrets {
  static func query(_ key: String) -> [String: Any] {
    [
      kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "Jarvis Companion",
      kSecAttrAccount as String: key,
    ]
  }
  static func get(_ key: String) -> String? {
    var q = query(key)
    q[kSecReturnData as String] = true
    var item: CFTypeRef?
    guard SecItemCopyMatching(q as CFDictionary, &item) == errSecSuccess, let data = item as? Data
    else { return nil }
    return String(data: data, encoding: .utf8)
  }
  static func set(_ key: String, _ value: String?) throws {
    let q = query(key)
    guard let value else {
      let status = SecItemDelete(q as CFDictionary)
      guard status == errSecSuccess || status == errSecItemNotFound else {
        throw ClientError("Keychain is locked")
      }
      return
    }
    let attrs: [String: Any] = [
      kSecValueData as String: Data(value.utf8),
      kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
    ]
    var status = SecItemUpdate(q as CFDictionary, attrs as CFDictionary)
    if status == errSecItemNotFound {
      status = SecItemAdd(q.merging(attrs) { _, v in v } as CFDictionary, nil)
    }
    guard status == errSecSuccess else {
      throw ClientError("Could not store the device credential")
    }
  }
}

final class PinDelegate: NSObject, URLSessionDelegate, URLSessionTaskDelegate {
  let pin: String
  init(pin: String) { self.pin = pin }
  func urlSession(
    _ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
  ) {
    guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
      let trust = challenge.protectionSpace.serverTrust,
      let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let leaf = chain.first,
      SHA256.hash(data: SecCertificateCopyData(leaf) as Data).map({ String(format: "%02x", $0) })
        .joined() == pin
    else {
      completionHandler(.cancelAuthenticationChallenge, nil)
      return
    }
    completionHandler(.useCredential, URLCredential(trust: trust))
  }
  func urlSession(
    _ session: URLSession, task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse,
    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void
  ) {
    completionHandler(nil)
  }
}

struct Pairing {
  let base: URL, token: String, pin: String
  init(_ link: String) throws {
    guard var c = URLComponents(string: link), c.scheme == "https", c.host != nil, c.user == nil,
      c.password == nil,
      c.query == nil, ["", "/"].contains(c.path), let fragment = c.fragment
    else { throw ClientError("Paste the complete mobile pairing link from Jarvis") }
    let parts = fragment.split(separator: ".")
    guard parts.count == 2, parts[0].count >= 32, parts[1].count == 64,
      parts[1].allSatisfy({ $0.isHexDigit })
    else {
      throw ClientError("The pairing link is incomplete")
    }
    token = String(parts[0])
    pin = String(parts[1])
    c.fragment = nil
    guard let url = c.url else { throw ClientError("Invalid Mac address") }
    base = url
  }
}

struct RemoteMirror {
  let file: URL, key: SymmetricKey
  init(_ link: String) throws {
    guard var c = URLComponents(string: link), c.scheme == "https", c.host != nil, c.user == nil,
      c.password == nil,
      let fragment = c.fragment, fragment.hasPrefix("k="),
      let bytes = Self.base64(String(fragment.dropFirst(2))), bytes.count == 32
    else {
      throw ClientError("Use the encrypted HUD link containing #k=")
    }
    c.fragment = nil
    c.query = nil
    guard let url = c.url else { throw ClientError("Invalid mirror address") }
    file =
      url.lastPathComponent == "index.html"
      ? url.deletingLastPathComponent().appendingPathComponent("status.enc")
      : url.appendingPathComponent("status.enc")
    key = SymmetricKey(data: bytes)
  }
  static func base64(_ text: String) -> Data? {
    let s = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
    return Data(base64Encoded: s + String(repeating: "=", count: (4 - s.count % 4) % 4))
  }
  func fetch() async throws -> Data {
    var request = URLRequest(
      url: file, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 8)
    request.httpShouldHandleCookies = false
    let (data, response) = try await URLSession.shared.data(for: request)
    guard (response as? HTTPURLResponse)?.statusCode == 200 else {
      throw ClientError("Mirror unavailable")
    }
    return try decrypt(data)
  }

  func decrypt(_ data: Data) throws -> Data {
    struct Box: Decodable { let iv, ct: String }
    let box = try JSONDecoder().decode(Box.self, from: data)
    guard let nonce = Self.base64(box.iv), let bytes = Self.base64(box.ct), bytes.count >= 16 else {
      throw ClientError("Invalid encrypted snapshot")
    }
    return try AES.GCM.open(
      AES.GCM.SealedBox(
        nonce: AES.GCM.Nonce(data: nonce),
        ciphertext: bytes.dropLast(16), tag: bytes.suffix(16)), using: key)
  }
}
