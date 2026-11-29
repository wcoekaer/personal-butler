import AVFoundation
import PhotosUI
import SoundAnalysis
import Speech
import SwiftUI

struct SceneCamera: UIViewControllerRepresentable {
  let result: (UIImage?) -> Void
  func makeCoordinator() -> Coordinator { Coordinator(result) }
  func makeUIViewController(context: Context) -> UIImagePickerController {
    let v = UIImagePickerController()
    v.sourceType = .camera
    v.cameraCaptureMode = .photo
    v.delegate = context.coordinator
    return v
  }
  func updateUIViewController(_ uiViewController: UIImagePickerController, context: Context) {}
  final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate
  {
    let result: (UIImage?) -> Void
    init(_ result: @escaping (UIImage?) -> Void) { self.result = result }
    func imagePickerControllerDidCancel(_ picker: UIImagePickerController) { result(nil) }
    func imagePickerController(
      _ picker: UIImagePickerController,
      didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]
    ) { result(info[.originalImage] as? UIImage) }
  }
}

func sceneJPEG(_ image: UIImage) -> Data? {
  let s = image.size
  guard max(s.width, s.height) > 0 else { return nil }
  let ratio = min(1, 1000 / max(s.width, s.height))
  let size = CGSize(width: s.width * ratio, height: s.height * ratio)
  let format = UIGraphicsImageRendererFormat()
  format.scale = 1
  format.opaque = true
  return UIGraphicsImageRenderer(size: size, format: format).image { _ in
    image.draw(in: CGRect(origin: .zero, size: size))
  }.jpegData(compressionQuality: 0.67)
}

final class SoundLabels: NSObject, SNResultsObserving {
  var scores: [String: Double] = [:]
  func request(_ request: SNRequest, didProduce result: SNResult) {
    guard let result = result as? SNClassificationResult else { return }
    for c in result.classifications.prefix(3) where c.confidence >= 0.55 {
      scores[c.identifier] = max(scores[c.identifier] ?? 0, c.confidence)
    }
  }
}

@MainActor
final class GuardAudio: ObservableObject {
  @Published var working = false
  @Published var message = ""
  @Published var transcript = ""
  @Published var labels: [String] = []
  private var engine: AVAudioEngine?
  private var recognition: SFSpeechRecognitionTask?
  private var recorder: AVAudioRecorder?
  private var generation = UUID()
  let speaker = AVSpeechSynthesizer()
  func stop() {
    generation = UUID()
    recognition?.cancel()
    recognition = nil
    if let engine {
      engine.stop()
      engine.inputNode.removeTap(onBus: 0)
    }
    engine = nil
    recorder?.stop()
    recorder = nil
    speaker.stopSpeaking(at: .immediate)
    try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    working = false
  }
  private func enable() async throws {
    guard await AVAudioApplication.requestRecordPermission() else {
      throw ClientError("Microphone permission required. You can still type a question.")
    }
    let audio = AVAudioSession.sharedInstance()
    try audio.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker])
    try audio.setActive(true)
  }
  func speak(_ text: String) {
    speaker.stopSpeaking(at: .immediate)
    speaker.speak(AVSpeechUtterance(string: text))
  }
  func dictate() async {
    stop()
    working = true
    let run = generation
    do {
      try await enable()
      let auth = await withCheckedContinuation { cont in
        SFSpeechRecognizer.requestAuthorization { cont.resume(returning: $0) }
      }
      guard generation == run else { return }
      guard auth == .authorized, let sr = SFSpeechRecognizer(), sr.isAvailable,
        sr.supportsOnDeviceRecognition
      else { throw ClientError("On-device dictation unavailable. Use the keyboard.") }
      let e = AVAudioEngine()
      engine = e
      let req = SFSpeechAudioBufferRecognitionRequest()
      req.requiresOnDeviceRecognition = true
      req.shouldReportPartialResults = true
      e.inputNode.installTap(
        onBus: 0, bufferSize: 1024, format: e.inputNode.outputFormat(forBus: 0)
      ) { b, _ in req.append(b) }
      recognition = sr.recognitionTask(with: req) { [weak self] result, error in
        Task { @MainActor in
          guard let self, self.generation == run else { return }
          if let result { self.transcript = result.bestTranscription.formattedString }
          if result?.isFinal == true || error != nil { self.stop() }
        }
      }
      try e.start()
      message = "Listening · tap Stop when finished"
      try? await Task.sleep(for: .seconds(30))
      if generation == run { stop() }
    } catch {
      stop()
      message = error.localizedDescription
    }
  }
  func sample() async {
    stop()
    working = true
    labels = []
    let run = generation
    let file = FileManager.default.temporaryDirectory.appendingPathComponent(
      UUID().uuidString + ".caf")
    defer {
      try? FileManager.default.removeItem(at: file)
      if generation == run { stop() }
    }
    do {
      try await enable()
      guard generation == run else { return }
      let r = try AVAudioRecorder(
        url: file,
        settings: [
          AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 44100, AVNumberOfChannelsKey: 1,
          AVLinearPCMBitDepthKey: 16,
        ])
      recorder = r
      guard r.record(forDuration: 5) else { throw ClientError("Microphone recording unavailable") }
      message = "Listening for five seconds…"
      try await Task.sleep(for: .seconds(5.1))
      guard generation == run else { return }
      r.stop()
      let found = try await Task.detached {
        let observer = SoundLabels()
        let analyzer = try SNAudioFileAnalyzer(url: file)
        let request = try SNClassifySoundRequest(classifierIdentifier: .version1)
        try analyzer.add(request, withObserver: observer)
        analyzer.analyze()
        return observer.scores.sorted { $0.value > $1.value }.prefix(3).map {
          $0.key.replacingOccurrences(of: "_", with: " ")
        }
      }.value
      guard generation == run else { return }
      labels = found
      message =
        found.isEmpty
        ? "No clear sound match in this sample."
        : "Possible sounds · " + found.joined(separator: ", ")
    } catch { message = error.localizedDescription }
  }
}
