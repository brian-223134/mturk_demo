// swift sb/frames.swift <n> <width> <outdir> <mp4>... : n frames spread evenly over each clip, written as <outdir>/<name>_<k>.jpg (macOS only)
import AppKit
import AVFoundation

let a = CommandLine.arguments, n = Int(a[1])!, width = Double(a[2])!, out = a[3]
for p in a[4...] {
    let asset = AVURLAsset(url: URL(fileURLWithPath: p)), g = AVAssetImageGenerator(asset: asset)
    (g.requestedTimeToleranceBefore, g.requestedTimeToleranceAfter, g.maximumSize) = (.zero, .zero, CGSize(width: width, height: width))
    let d = CMTimeGetSeconds(asset.tracks(withMediaType: .video)[0].timeRange.duration)
    let name = ((p as NSString).lastPathComponent as NSString).deletingPathExtension
    for k in 0..<n {
        let im = try g.copyCGImage(at: CMTime(seconds: d * (Double(k) + 0.5) / Double(n), preferredTimescale: 6000), actualTime: nil)
        try NSBitmapImageRep(cgImage: im).representation(using: .jpeg, properties: [.compressionFactor: 0.8])!
            .write(to: URL(fileURLWithPath: "\(out)/\(name)_\(k).jpg"))
    }
}
