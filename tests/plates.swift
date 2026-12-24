// plates <out.jpg>        a gray picture with made-up license plates of different sizes, for test_sight.py
// plates read <in.jpg>    every text that can be read in a picture, enlarged four times first
import AppKit
import Vision

let args = CommandLine.arguments
if args[1] == "read" {
    guard let src = NSBitmapImageRep(data: try! Data(contentsOf: URL(fileURLWithPath: args[2])))?.cgImage else { exit(2) }
    let w = min(src.width * 4, 4096), h = src.height * w / src.width
    let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
    ctx.interpolationQuality = .high
    ctx.draw(src, in: CGRect(x: 0, y: 0, width: w, height: h))
    let r = VNRecognizeTextRequest()
    r.recognitionLevel = .fast
    r.usesLanguageCorrection = false
    var p: CVPixelBuffer?                                    // drawn here by the processor, see helpers/look/look.swift
    CVPixelBufferCreate(nil, w, h, kCVPixelFormatType_32BGRA, nil, &p)
    CVPixelBufferLockBaseAddress(p!, [])
    CGContext(data: CVPixelBufferGetBaseAddress(p!), width: w, height: h, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(p!), space: CGColorSpaceCreateDeviceRGB(),
              bitmapInfo: CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.noneSkipFirst.rawValue)!.draw(ctx.makeImage()!, in: CGRect(x: 0, y: 0, width: w, height: h))
    CVPixelBufferUnlockBaseAddress(p!, [])
    try! VNImageRequestHandler(cvPixelBuffer: p!).perform([r])
    print((r.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n"))
    exit(0)
}
let W = 1920, H = 1080
let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: W, pixelsHigh: H, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                           colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
NSColor(white: 0.45, alpha: 1).setFill()
NSRect(x: 0, y: 0, width: W, height: H).fill()
for (i, (plate, width)) in [("2AAA222", 60.0), ("3BBB333", 90), ("4CCC444", 130), ("5DDD555", 180), ("6EEE666", 240), ("7ABC123", 320)].enumerated() {
    let box = NSRect(x: 60 + Double(i % 3) * 600, y: i < 3 ? 700 : 300, width: width, height: width / 2)
    NSColor.white.setFill()
    box.fill()
    let text = NSAttributedString(string: plate, attributes: [.font: NSFont.boldSystemFont(ofSize: width / 5), .foregroundColor: NSColor.black])
    text.draw(at: NSPoint(x: box.midX - text.size().width / 2, y: box.midY - text.size().height / 2))
}
NSGraphicsContext.current?.flushGraphics()
try! rep.representation(using: .jpeg, properties: [.compressionFactor: 0.9])!.write(to: URL(fileURLWithPath: args[1]))
