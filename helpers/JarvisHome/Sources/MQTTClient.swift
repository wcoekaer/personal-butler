// Minimal MQTT 3.1.1 client (QoS 0, optional retain) over TCP using
// Network.framework. Reconnects automatically and keeps the session alive.
// Publishes, and listens to the one topic it is given.

import Foundation
import Network

final class MQTTClient {
    private let host: String
    private let port: UInt16
    private let username: String?
    private let password: String?
    private let clientID: String
    private let queue = DispatchQueue(label: "mqtt")
    private var connection: NWConnection?
    private var connected = false
    private var pingTimer: DispatchSourceTimer?
    private var incoming = Data()
    var onStatus: ((String) -> Void)?
    /// Set before start(): the one topic to listen to, and what to do with a live (not retained) message.
    var commandTopic: String?
    var onCommand: ((Data) -> Void)?

    init(host: String, port: UInt16 = 1883, username: String?, password: String?, clientID: String) {
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.clientID = clientID
    }

    func start() { queue.async { self.connect() } }

    private func connect() {
        connected = false
        incoming = Data()
        let conn = NWConnection(host: NWEndpoint.Host(host), port: NWEndpoint.Port(rawValue: port)!, using: .tcp)
        connection = conn
        conn.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            switch state {
            case .ready:
                self.sendConnect()
                self.receive()
            case .failed(let err), .waiting(let err):
                self.onStatus?("MQTT error: \(err)")
                self.scheduleReconnect()
            case .cancelled:
                break
            default:
                break
            }
        }
        conn.start(queue: queue)
    }

    private func scheduleReconnect() {
        connected = false
        pingTimer?.cancel()
        connection?.cancel()
        connection = nil
        queue.asyncAfter(deadline: .now() + 10) { [weak self] in
            if self?.connection == nil { self?.connect() }
        }
    }

    private func receive() {
        connection?.receive(minimumIncompleteLength: 1, maximumLength: 4096) { [weak self] data, _, done, error in
            guard let self else { return }
            var intact = true
            if let data {
                self.incoming.append(data)
                intact = self.takePackets()
            }
            if done || error != nil || !intact {
                self.scheduleReconnect()
            } else {
                self.receive()
            }
        }
    }

    /// Handle every complete packet that has arrived. False when the stream makes no sense: start over.
    private func takePackets() -> Bool {
        while let (header, body, used) = MQTTClient.firstPacket(in: incoming) {
            guard used > 0 else { return false }
            incoming.removeFirst(used)
            incoming = Data(incoming)  // indices start at 0 again
            handle(header, body)
        }
        return incoming.count < 70_000
    }

    /// (type and flags, body, bytes used) of the first packet, nil when it is not complete yet,
    /// and 0 bytes used when its length is not valid.
    static func firstPacket(in data: Data) -> (UInt8, Data, Int)? {
        let bytes = [UInt8](data.prefix(5))
        var length = 0, shift = 0, at = 1
        while true {
            guard at <= 4 else { return (0, Data(), 0) }
            guard at < bytes.count else { return nil }
            length |= Int(bytes[at] & 0x7F) << shift
            shift += 7
            at += 1
            if bytes[at - 1] & 0x80 == 0 { break }
        }
        guard length <= 65_536 else { return (0, Data(), 0) }
        guard data.count >= at + length else { return nil }
        let start = data.startIndex + at
        return (bytes[0], Data(data[start..<(start + length)]), at + length)
    }

    private func handle(_ header: UInt8, _ body: Data) {
        let bytes = [UInt8](body)
        switch header >> 4 {
        case 2:  // CONNACK
            guard bytes.count >= 2 else { return }
            if bytes[1] == 0 {
                connected = true
                onStatus?("MQTT connected to \(host)")
                startPing()
                if let commandTopic {
                    // SUBSCRIBE, packet id 1, QoS 0
                    connection?.send(content: packet(0x82, Data([0, 1]) + mqttString(commandTopic) + Data([0])), completion: .idempotent)
                }
            } else {
                onStatus?("MQTT refused (code \(bytes[1]))")
            }
        case 3:  // PUBLISH: only live messages (never a retained one) on exactly our topic
            guard header & 0x01 == 0, bytes.count >= 2 else { return }
            let length = Int(bytes[0]) << 8 | Int(bytes[1])
            var at = 2 + length
            guard bytes.count >= at, String(decoding: bytes[2..<at], as: UTF8.self) == commandTopic else { return }
            if header & 0x06 != 0 { at += 2 }  // packet id with QoS 1 or 2
            guard bytes.count >= at else { return }
            onCommand?(Data(bytes[at...]))
        default:
            break  // SUBACK, PINGRESP
        }
    }

    private func startPing() {
        pingTimer?.cancel()
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now() + 30, repeating: 30)
        t.setEventHandler { [weak self] in self?.connection?.send(content: Data([0xC0, 0x00]), completion: .idempotent) }
        t.resume()
        pingTimer = t
    }

    private func sendConnect() {
        var vh = Data()
        vh.append(mqttString("MQTT"))
        vh.append(0x04)  // protocol level 3.1.1
        var flags: UInt8 = 0x02  // clean session
        if username != nil { flags |= 0x80 }
        if password != nil { flags |= 0x40 }
        vh.append(flags)
        vh.append(contentsOf: [0x00, 0x3C])  // keepalive 60s
        var payload = mqttString(clientID)
        if let u = username { payload.append(mqttString(u)) }
        if let p = password { payload.append(mqttString(p)) }
        connection?.send(content: packet(0x10, vh + payload), completion: .idempotent)
    }

    func publish(_ topic: String, _ message: String, retain: Bool = false) {
        queue.async {
            guard self.connected else { return }
            let body = self.mqttString(topic) + Data(message.utf8)
            self.connection?.send(content: self.packet(retain ? 0x31 : 0x30, body), completion: .idempotent)
        }
    }

    private func mqttString(_ s: String) -> Data {
        let bytes = Data(s.utf8)
        return Data([UInt8(bytes.count >> 8), UInt8(bytes.count & 0xFF)]) + bytes
    }

    private func packet(_ header: UInt8, _ body: Data) -> Data {
        var out = Data([header])
        var len = body.count
        repeat {
            var byte = UInt8(len % 128)
            len /= 128
            if len > 0 { byte |= 0x80 }
            out.append(byte)
        } while len > 0
        return out + body
    }
}
