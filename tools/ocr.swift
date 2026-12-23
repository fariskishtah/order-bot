// Reads text from images with Apple's on-device Vision model. Nothing leaves the Mac.
// Usage: ocr image...   Prints one JSON object per image: {"path", "lines": [{"text", "confidence", "x", "y", "w", "h"}]}
// Coordinates are fractions of the image, with y measured from the top.
import Foundation
import Vision

for path in CommandLine.arguments.dropFirst() {
    var out: [String: Any] = ["path": path]
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["ar-SA", "en-US"]
    request.usesLanguageCorrection = false
    do {
        try VNImageRequestHandler(url: URL(fileURLWithPath: path)).perform([request])
        out["lines"] = (request.results ?? []).compactMap { r -> [String: Any]? in
            guard let best = r.topCandidates(1).first else { return nil }
            let b = r.boundingBox
            return ["text": best.string, "confidence": best.confidence,
                    "x": b.minX, "y": 1 - b.maxY, "w": b.width, "h": b.height]
        }
    } catch { out["error"] = error.localizedDescription }
    let data = try! JSONSerialization.data(withJSONObject: out)
    print(String(data: data, encoding: .utf8)!)
    fflush(stdout)
}
