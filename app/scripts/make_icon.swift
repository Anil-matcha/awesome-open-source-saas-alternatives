#!/usr/bin/env swift
// Generate OpenSkydive's macOS AppIcon.icns from the parachute mark.
// Usage: swift app/scripts/make_icon.swift [output.icns]
import AppKit
import CoreGraphics
import Foundation

let outPath = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "app/Resources/AppIcon.icns"

func color(_ hex: UInt32, alpha: CGFloat = 1.0) -> CGColor {
    CGColor(
        colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!,
        components: [
            CGFloat((hex >> 16) & 0xFF) / 255.0,
            CGFloat((hex >> 8) & 0xFF) / 255.0,
            CGFloat(hex & 0xFF) / 255.0,
            alpha,
        ]
    )!
}

func drawIcon(size px: Int) -> NSBitmapImageRep {
    let s = CGFloat(px)
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: px,
        pixelsHigh: px,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!
    rep.size = NSSize(width: s, height: s)

    NSGraphicsContext.saveGraphicsState()
    let ctx = NSGraphicsContext(bitmapImageRep: rep)!.cgContext
    let cs = CGColorSpace(name: CGColorSpace.sRGB)!

    // Flip to top-left origin so DropShape coordinates match SwiftUI directly.
    ctx.translateBy(x: 0, y: s)
    ctx.scaleBy(x: 1, y: -1)

    // Standard macOS Big Sur+ icon inset (~9.7% margin, continuous-feel rounded rect).
    let inset = s * (100.0 / 1024.0)
    let box = CGRect(x: inset, y: inset, width: s - 2 * inset, height: s - 2 * inset)
    let radius = box.width * 0.225
    let squircle = CGPath(roundedRect: box, cornerWidth: radius, cornerHeight: radius, transform: nil)

    // Subtle outer elevation shadow.
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.018), blur: s * 0.032, color: color(0x000000, alpha: 0.32))
    ctx.addPath(squircle)
    ctx.setFillColor(color(0x0E1222))
    ctx.fillPath()
    ctx.restoreGState()

    // Clip to squircle for background + glow + rim.
    ctx.saveGState()
    ctx.addPath(squircle)
    ctx.clip()

    // Stratos midnight gradient background.
    let bgGrad = CGGradient(
        colorsSpace: cs,
        colors: [color(0x1C233B), color(0x12172A), color(0x0B0E1A)] as CFArray,
        locations: [0.0, 0.55, 1.0]
    )!
    ctx.drawLinearGradient(
        bgGrad,
        start: CGPoint(x: box.minX, y: box.minY),
        end: CGPoint(x: box.maxX, y: box.maxY),
        options: []
    )

    // Soft warm canopy ambient glow behind the Drop.
    let glowGrad = CGGradient(
        colorsSpace: cs,
        colors: [color(0xFF6233, alpha: 0.34), color(0xFF6233, alpha: 0.10), color(0xFF6233, alpha: 0.0)] as CFArray,
        locations: [0.0, 0.45, 1.0]
    )!
    let glowCenter = CGPoint(x: box.midX + box.width * 0.04, y: box.midY + box.height * 0.06)
    ctx.drawRadialGradient(
        glowGrad,
        startCenter: glowCenter,
        startRadius: 0,
        endCenter: glowCenter,
        endRadius: box.width * 0.58,
        options: []
    )

    // Subtle crisp glass inner rim.
    ctx.addPath(squircle)
    ctx.setStrokeColor(color(0xFFFFFF, alpha: 0.14))
    ctx.setLineWidth(max(1.0, s * 0.008))
    ctx.strokePath()

    // Parachute geometry on a 28x28 box.
    let dropBoxSize = box.width * 0.72
    let dropOrigin = CGPoint(
        x: box.midX - dropBoxSize * 0.50,
        y: box.midY - dropBoxSize * 0.50
    )
    let k = dropBoxSize / 28.0
    func pt(_ x: CGFloat, _ y: CGFloat) -> CGPoint {
        CGPoint(x: dropOrigin.x + x * k, y: dropOrigin.y + y * k)
    }

    // Parachute mark: canopy (half disc), three lines, jumper.
    let dropPath = CGMutablePath()
    let canopyC = pt(14, 12)
    dropPath.addArc(center: canopyC, radius: 11 * k, startAngle: .pi, endAngle: 0, clockwise: false)
    dropPath.closeSubpath()
    let lines = CGMutablePath()
    for x in [CGFloat(3.4), 14, 24.6] {
        lines.move(to: pt(x, 12))
        lines.addLine(to: pt(14, 23))
    }
    dropPath.addPath(lines.copy(strokingWithWidth: 0.9 * k, lineCap: .round, lineJoin: .round, miterLimit: 4))
    dropPath.addEllipse(in: CGRect(x: pt(14, 23).x - 1.9 * k, y: pt(14, 23).y - 1.2 * k, width: 3.8 * k, height: 3.8 * k))

    // Drop shadow under the Drop mark.
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.02), blur: s * 0.045, color: color(0xFF4514, alpha: 0.42))
    ctx.addPath(dropPath)
    ctx.setFillColor(color(0xFF6233))
    ctx.fillPath()
    ctx.restoreGState()

    // Canopy gradient fill on the Drop.
    ctx.saveGState()
    ctx.addPath(dropPath)
    ctx.clip()
    let dropGrad = CGGradient(
        colorsSpace: cs,
        colors: [color(0xFF9666), color(0xFF6233), color(0xDF4216)] as CFArray,
        locations: [0.0, 0.52, 1.0]
    )!
    ctx.drawLinearGradient(
        dropGrad,
        start: pt(3, 3),
        end: pt(23, 24),
        options: []
    )

    // Signature tilted specular highlight pill (matching assets/openskydive-logo-light.png).
    ctx.saveGState()
    let specCenter = pt(13.6, 13.8)
    ctx.translateBy(x: specCenter.x, y: specCenter.y)
    ctx.rotate(by: -CGFloat.pi / 4.0)
    let specRect = CGRect(x: -4.2 * k, y: -2.4 * k, width: 8.4 * k, height: 4.8 * k)
    ctx.setFillColor(color(0xFFFFFF, alpha: 0.34))
    ctx.fillEllipse(in: specRect)
    ctx.restoreGState()

    ctx.restoreGState()  // unclip drop

    // Subtle crisp edge around the Drop for legibility at 16px/32px.
    ctx.addPath(dropPath)
    ctx.setStrokeColor(color(0xFFFFFF, alpha: 0.25))
    ctx.setLineWidth(max(0.75, s * 0.005))
    ctx.strokePath()

    ctx.restoreGState()  // unclip squircle
    NSGraphicsContext.restoreGraphicsState()
    return rep
}

let fm = FileManager.default
let tmpDir = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("OpenSkydive-\(ProcessInfo.processInfo.processIdentifier).iconset")
try? fm.removeItem(at: tmpDir)
try fm.createDirectory(at: tmpDir, withIntermediateDirectories: true)

// iconset names: icon_<pt>x<pt>.png and the 2x variant with an "@2x" suffix.
let specs: [(String, Int)] = [16, 32, 128, 256, 512].flatMap { pt in
    [1, 2].map { scale in ("icon_\(pt)x\(pt)\(scale == 2 ? "@" + "2x" : "").png", pt * scale) }
}

for (name, px) in specs {
    let rep = drawIcon(size: px)
    let data = rep.representation(using: .png, properties: [:])!
    try data.write(to: tmpDir.appendingPathComponent(name))
}

let outURL = URL(fileURLWithPath: outPath)
try fm.createDirectory(at: outURL.deletingLastPathComponent(), withIntermediateDirectories: true)

let proc = Process()
proc.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
proc.arguments = ["-c", "icns", tmpDir.path, "-o", outURL.path]
try proc.run()
proc.waitUntilExit()
guard proc.terminationStatus == 0 else {
    fputs("iconutil failed with status \(proc.terminationStatus)\n", stderr)
    exit(1)
}

// Keep a 512px preview copy only if OPENSKYDIVE_ICON_PREVIEW is set.
if let preview = ProcessInfo.processInfo.environment["OPENSKYDIVE_ICON_PREVIEW"], !preview.isEmpty {
    try? fm.removeItem(atPath: preview)
    try fm.copyItem(at: tmpDir.appendingPathComponent("icon_512x512.png"), to: URL(fileURLWithPath: preview))
}

try? fm.removeItem(at: tmpDir)
print("wrote \(outURL.path)")
