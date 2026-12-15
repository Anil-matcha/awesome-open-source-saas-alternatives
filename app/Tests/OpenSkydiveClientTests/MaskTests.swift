import CoreImage
import Foundation
import ImageIO
import Testing
@testable import OpenSkydiveClient
@testable import OpenSkydiveCore

/// emit()'s target-app masking (ScreenCapturer.maskedJPEG) on synthetic
/// captures: whatever ScreenCaptureKit hands over around the window (its drop
/// shadow, the pointer, anything else), only the window rectangles survive.
@Suite struct MaskTests {
    // FixtureApp's window as Quartz reports it, and the two frame shapes.
    static let window = (x: 1052.0, y: 670.0, w: 420.0, h: 272.0)
    static let crop = DisplayGeometry(id: 1, x: 1044, y: 662, widthPt: 436, heightPt: 288, scale: 2)  // window + 8 pt
    static let full = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1512, heightPt: 982, scale: 2)

    /// A gray capture of `w` x `h` pixels whose luma at (x, y) is `f(x, y)`.
    static func image(_ w: Int, _ h: Int, _ f: (Int, Int) -> UInt8) -> CIImage {
        var px = [UInt8](repeating: 255, count: w * h * 4)
        for y in 0..<h { for x in 0..<w { let v = f(x, y), o = (y * w + x) * 4; px[o] = v; px[o + 1] = v; px[o + 2] = v } }
        let cg = CGImage(width: w, height: h, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: w * 4,
                         space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipLast.rawValue),
                         provider: CGDataProvider(data: Data(px) as CFData)!, decode: nil, shouldInterpolate: false, intent: .defaultIntent)!
        return CIImage(cgImage: cg)
    }

    /// Decoded luma of a JPEG.
    static func luma(_ jpeg: Data) -> (w: Int, h: Int, px: [UInt8]) {
        let src = CGImageSourceCreateWithData(jpeg as CFData, nil)!
        let cg = CGImageSourceCreateImageAtIndex(src, 0, nil)!
        let w = cg.width, h = cg.height
        var rgba = [UInt8](repeating: 0, count: w * h * 4)
        let ctx = CGContext(data: &rgba, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: CGColorSpaceCreateDeviceRGB(),
                            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
        var out = [UInt8](repeating: 0, count: w * h)
        for i in 0..<(w * h) {
            let r = Int(rgba[i * 4]) * 77
            let g = Int(rgba[i * 4 + 1]) * 150
            let b = Int(rgba[i * 4 + 2]) * 29
            out[i] = UInt8((r + g + b) >> 8)
        }
        return (w, h, out)
    }

    /// Pixels brighter than 40 outside the window's box grown by `slack`
    /// (the perf guard's rule), and the size of that outside area.
    static func litOutside(_ l: (w: Int, h: Int, px: [UInt8]), box: (Int, Int, Int, Int), slack: Int) -> (lit: Int, area: Int) {
        var lit = 0, area = 0
        for y in 0..<l.h {
            for x in 0..<l.w {
                if x >= box.0 - slack, x < box.2 + slack, y >= box.1 - slack, y < box.3 + slack { continue }
                area += 1
                if l.px[y * l.w + x] > 40 { lit += 1 }
            }
        }
        return (lit, area)
    }

    /// A worst-case capture around a dark-mode window: a bright drop shadow
    /// fading out over 24 px, the pointer half over the border, and bright
    /// "other" content everywhere else. Window: dark fill, light 1 px edge,
    /// white text.
    static func scene(_ w: Int, _ h: Int, box: (Int, Int, Int, Int)) -> CIImage {
        image(w, h) { x, y in
            let inside = x >= box.0 && x < box.2 && y >= box.1 && y < box.3
            if inside {
                if x == box.0 || x == box.2 - 1 || y == box.1 || y == box.3 - 1 { return 120 }  // window edge highlight
                if y > box.1 + 40 && y < box.1 + 60 && x > box.0 + 40 && x < box.0 + 200 { return 235 }  // text
                return 35
            }
            if x >= box.2 && x < box.2 + 20 && y >= box.3 - 40 && y < box.3 - 10 { return 250 }  // pointer
            let d = max(box.0 - x, x - box.2 + 1, box.1 - y, y - box.3 + 1)
            return d <= 24 ? UInt8(200 - d * 4) : 220  // shadow, then other content
        }
    }

    @Test func shadowPointerAndEverythingElseAreMaskedInTheAppCrop() {
        // Window in crop pixels: 16 px (8 pt) in from each edge of 872 x 576.
        let box = (16, 16, 856, 560)
        let out = ScreenCapturer.maskedJPEG(Self.scene(872, 576, box: box), windows: [Self.window], width: 872, height: 576,
                                            area: Self.crop, quality: 0.7, context: CIContext())
        #expect(out != nil && out?.windows == 1)
        let l = Self.luma(out!.jpeg)
        #expect(l.w == 872 && l.h == 576)
        // Exact border, no slack: nothing lit at all once JPEG ringing is allowed 1 px.
        #expect(Self.litOutside(l, box: box, slack: 1).lit == 0)
        // The perf guard's rule (4 px slack) sees 0 of its border lit.
        let g = Self.litOutside(l, box: box, slack: 4)
        #expect(g.lit == 0 && g.area > 0)
        // The window itself survives (text still bright).
        #expect(l.px[66 * 872 + 100] > 200)
    }

    @Test func shadowPointerAndEverythingElseAreMaskedInTheFullFrame() {
        // Full 1280 x 831 frame of the 1512 x 982 pt display: window at 1052,670 pt.
        let k = 1280.0 / 1512.0
        let box = (Int(1052 * k), Int(670 * k), Int(1472 * k), Int(942 * k))
        let out = ScreenCapturer.maskedJPEG(Self.scene(1280, 831, box: box), windows: [Self.window], width: 1280, height: 831,
                                            area: Self.full, quality: 0.7, context: CIContext())
        #expect(out != nil)
        let l = Self.luma(out!.jpeg)
        #expect(Self.litOutside(l, box: box, slack: 2).lit == 0)
    }

    @Test func noWindowInTheFrameMeansNoFrame() {
        let other = (x: 10.0, y: 10.0, w: 200.0, h: 100.0)  // far outside the crop
        #expect(ScreenCapturer.maskedJPEG(Self.image(872, 576) { _, _ in 220 }, windows: [other], width: 872, height: 576,
                                          area: Self.crop, quality: 0.7, context: CIContext()) == nil)
        #expect(ScreenCapturer.maskedJPEG(Self.image(872, 576) { _, _ in 220 }, windows: [], width: 872, height: 576,
                                          area: Self.crop, quality: 0.7, context: CIContext()) == nil)
    }

    /// What can light the guard's border after masking: only the app's own
    /// window pixels where the guard does not expect them. A window 4 pt to
    /// the right of where the guard measured it puts an 8 px strip of window
    /// into the border, 4 px past the guard's slack; for a light window that
    /// is about 6% of the border, the size of the block seen live.
    @Test func aWindowFourPointsOffTheGuardsGeometryLightsAStrip() {
        let guardBox = (16, 16, 856, 560)
        let moved = (x: 1056.0, y: 670.0, w: 420.0, h: 272.0)
        let movedBox = (24, 16, 864, 560)
        let light = Self.image(872, 576) { x, y in
            x >= movedBox.0 && x < movedBox.2 && y >= movedBox.1 && y < movedBox.3 ? 230 : 220
        }
        let out = ScreenCapturer.maskedJPEG(light, windows: [moved], width: 872, height: 576, area: Self.crop, quality: 0.7, context: CIContext())!
        let g = Self.litOutside(Self.luma(out.jpeg), box: guardBox, slack: 4)
        let share = Double(g.lit) / Double(g.area)
        #expect(share > 0.04 && share < 0.09)
        // The same shift of the dark-mode fixture barely registers.
        let dark = Self.image(872, 576) { x, y in x >= movedBox.0 && x < movedBox.2 && y >= movedBox.1 && y < movedBox.3 ? 35 : 220 }
        let d = ScreenCapturer.maskedJPEG(dark, windows: [moved], width: 872, height: 576, area: Self.crop, quality: 0.7, context: CIContext())!
        #expect(Self.litOutside(Self.luma(d.jpeg), box: guardBox, slack: 4).lit < 50)
    }
}
