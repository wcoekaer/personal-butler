// look <in.jpg> <out.jpg> [vehicle]
//
// What Apple's recognition sees in a camera picture, as JSON on standard output, and a smaller copy of the picture without
// readable license plates: every text that is not a known company name is blacked out, and with a vehicle in the picture (or
// when the caller says there is one) the copy is so small that a plate cannot be read. Runs on this Mac only.
//
// Recognition can be blind without saying so: with a failing graphics chip Vision saw a black picture and called it a night sky.
// So the picture is drawn into memory here, by the processor, with a strip below it that carries a known word. When the reader
// doesn't find that word in the same pass, there is no copy at all.
import CoreGraphics
import CoreML
import CoreText
import CoreVideo
import Foundation
import ImageIO
import UniformTypeIdentifiers
import Vision

func stop(_ code: Int32, _ why: String) -> Never { FileHandle.standardError.write(Data((why + "\n").utf8)); exit(code) }
DispatchQueue.global().asyncAfter(deadline: .now() + 8) { stop(9, "recognition took too long") }

let args = CommandLine.arguments
guard args.count >= 3, let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: args[1]) as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(src, 0, nil) else { stop(2, "no picture") }
let companies: [String] = ["amazon", "prime", "ups", "fedex", "usps", "dhl", "ontrac", "lasership", "pg&e", "comcast", "xfinity", "at&t", "instacart",
                           "doordash", "recology", "costco", "sheriff", "police", "ambulance"]
let vehicles: Set<String> = ["car", "truck", "van", "suv", "bus", "automobile", "vehicle", "motorcycle", "pickup_truck", "sportscar", "semi_truck", "wheel", "tire", "license_plate"]

let classify = VNClassifyImageRequest(), animals = VNRecognizeAnimalsRequest(), people = VNDetectHumanRectanglesRequest()
let text = VNRecognizeTextRequest(), areas = VNDetectTextRectanglesRequest()
people.upperBodyOnly = false
text.recognitionLevel = .fast                      // the accurate one can wait forever
text.usesLanguageCorrection = false
let all: [VNRequest] = [classify, animals, people, text, areas]
for r in all {                                      // never the graphics chip, see above
    guard let stages = try? r.supportedComputeStageDevices else { continue }
    for (stage, devices) in stages {
        let neural = devices.first { if case .neuralEngine = $0 { return true } else { return false } }
        let cpu = devices.first { if case .cpu = $0 { return true } else { return false } }
        if let d = neural ?? cpu { r.setComputeDevice(d, for: stage) }
    }
}
let strip = max(64, image.width / 24), tall = image.height + strip
var room: CVPixelBuffer?
CVPixelBufferCreate(nil, image.width, tall, kCVPixelFormatType_32BGRA, [kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary] as CFDictionary, &room)
guard let pixels = room, CVPixelBufferLockBaseAddress(pixels, []) == kCVReturnSuccess,
      let paper = CGContext(data: CVPixelBufferGetBaseAddress(pixels), width: image.width, height: tall, bitsPerComponent: 8,
                            bytesPerRow: CVPixelBufferGetBytesPerRow(pixels), space: CGColorSpaceCreateDeviceRGB(),
                            bitmapInfo: CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.noneSkipFirst.rawValue) else { stop(4, "no room to draw") }
paper.setFillColor(red: 1, green: 1, blue: 1, alpha: 1)
paper.fill(CGRect(x: 0, y: 0, width: image.width, height: strip))
let known = "HOUSE 4821"
let font = CTFontCreateWithName("Helvetica-Bold" as CFString, CGFloat(strip) * 0.6, nil)
let word = CFAttributedStringCreate(nil, known as CFString, [kCTFontAttributeName: font] as CFDictionary)!
paper.textPosition = CGPoint(x: strip, y: strip / 4)
CTLineDraw(CTLineCreateWithAttributedString(word), paper)
paper.draw(image, in: CGRect(x: 0, y: strip, width: image.width, height: image.height))
CVPixelBufferUnlockBaseAddress(pixels, [])
do { try VNImageRequestHandler(cvPixelBuffer: pixels).perform(all) } catch { stop(3, "recognition failed") }

// a box in the picture itself, or nil for what is in the strip
func inPicture(_ b: CGRect) -> CGRect? {
    let y = (b.minY * CGFloat(tall) - CGFloat(strip)) / CGFloat(image.height), h = b.height * CGFloat(tall) / CGFloat(image.height)
    return y + h / 2 <= 0 ? nil : CGRect(x: b.minX, y: y, width: b.width, height: h)
}
guard (text.results ?? []).contains(where: { inPicture($0.boundingBox) == nil && ($0.topCandidates(1).first?.string ?? "").contains("4821") }) else {
    stop(8, "the reader is blind")
}

func company(_ line: String) -> String? {
    let words = line.lowercased().split(whereSeparator: { !($0.isLetter || $0 == "&") }).map(String.init)
    for c in companies where words.contains(c) { return c }
    return nil
}
var hide: [CGRect] = [], keep: [CGRect] = [], found = Set<String>()
for t in text.results ?? [] {
    guard let box = inPicture(t.boundingBox) else { continue }
    let line = t.topCandidates(1).first?.string ?? ""
    if let c = company(line), line.rangeOfCharacter(from: .decimalDigits) == nil { found.insert(c); keep.append(box) } else { hide.append(box) }
}
for a in areas.results ?? [] {
    guard let box = inPicture(a.boundingBox) else { continue }
    if !keep.contains(where: { $0.insetBy(dx: -0.01, dy: -0.01).contains(box) }) { hide.append(box) }
}
var labels: [String: Double] = [:]
for c in classify.results ?? [] where c.confidence > 0.1 { labels[c.identifier] = Double((c.confidence * 100).rounded() / 100) }
let vehicle = args.contains("vehicle") || labels.keys.contains(where: { vehicles.contains($0) })

let longest: CGFloat = vehicle ? 448 : 768
let scale = min(1, longest / CGFloat(max(image.width, image.height)))
let w = Int(CGFloat(image.width) * scale), h = Int(CGFloat(image.height) * scale)
guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                          bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { stop(4, "no room to draw") }
ctx.interpolationQuality = .high
ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
ctx.setFillColor(red: 0, green: 0, blue: 0, alpha: 1)
for r in hide {
    let box = CGRect(x: r.minX * CGFloat(w), y: r.minY * CGFloat(h), width: r.width * CGFloat(w), height: r.height * CGFloat(h))
    ctx.fill(box.insetBy(dx: -max(4, box.width * 0.12), dy: -max(3, box.height * 0.25)))
}
guard let small = ctx.makeImage(),
      let dst = CGImageDestinationCreateWithURL(URL(fileURLWithPath: args[2]) as CFURL, UTType.jpeg.identifier as CFString, 1, nil) else { stop(5, "cannot write") }
CGImageDestinationAddImage(dst, small, [kCGImageDestinationLossyCompressionQuality: 0.7] as CFDictionary)
guard CGImageDestinationFinalize(dst) else { stop(6, "cannot write") }
let names = Set((animals.results ?? []).flatMap { $0.labels.map { $0.identifier.lowercased() } })
let out: [String: Any] = ["people": people.results?.count ?? 0, "animals": names.sorted(), "labels": labels, "companies": found.sorted(),
                          "vehicle": vehicle, "hidden": hide.count, "size": [w, h]]
guard let json = try? JSONSerialization.data(withJSONObject: out, options: [.sortedKeys]) else { stop(7, "no answer") }
FileHandle.standardOutput.write(json + Data("\n".utf8))
