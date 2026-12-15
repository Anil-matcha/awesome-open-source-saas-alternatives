import AppKit
import OpenSkydiveClient
import OpenSkydiveCore
import SwiftUI

/// `openskydive-client draw-shots --fixture PATH [--fixture-dark PATH] --out DIR`
///
/// Screenshots of every drawing over FixtureApp, rendered offscreen with
/// ImageRenderer: the background is FixtureApp's own render
/// (`FixtureApp --render`), so nothing on the real screen is read and no
/// model runs. app/scripts/draw-shots.sh runs both steps.
enum DrawShotsCommand {
    static let size = CGSize(width: 960, height: 600)
    /// The FixtureApp window's top-left in the scene; its content starts 28 pt lower.
    static let window = CGPoint(x: 270, y: 120)

    /// A point of FixtureApp's content in scene points.
    static func fx(_ x: Double, _ y: Double) -> CGPoint { CGPoint(x: window.x + x, y: window.y + 28 + y) }
    static func fr(_ x: Double, _ y: Double, _ w: Double, _ h: Double) -> CGRect {
        CGRect(origin: fx(x, y), size: CGSize(width: w, height: h))
    }

    // FixtureApp's controls after a search for "invoice" (from --render's JSON and the picture).
    static let field = fr(20, 58, 306, 24)
    static let search = fr(334, 58, 66, 24)
    static let results = fr(20, 96, 165, 18)
    static let result1 = fr(20, 126, 92, 18)
    static let result2 = fr(20, 156, 94, 18)
    static let send = fr(20, 261, 55, 24)

    static let mapping = Mapping(shotW: Int(size.width), shotH: Int(size.height),
                                 display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: size.width, heightPt: size.height, scale: 2))
    static let bounds = CGRect(origin: .zero, size: size)

    /// A drawing as the client makes it: from a parsed line (scene points)
    /// or on an element's frame.
    static func item(_ line: String, element: CGRect? = nil, start: Double = 0) -> DrawItem {
        guard case .draw(let spec)? = CommandParser.parse(line, width: Int(size.width), height: Int(size.height))?.command else {
            fail("draw-shots: bad line \(line)")
        }
        guard let place = DrawGeometry.place(spec, mapping: mapping, element: element, bounds: bounds)
                ?? (spec.shape == .answer ? DrawPlacement(rect: .zero, anchor: .zero) : nil) else {
            fail("draw-shots: cannot place \(line)")
        }
        var time = 0.45
        if spec.shape.isInk || spec.shape == .stroke {
            time = Polyline.duration(place.points, speed: Double(spec.speed ?? (spec.shape == .marker ? 900 : 700)))
        }
        return DrawItem(spec: spec, place: place, start: start, drawTime: time, onElement: element != nil)
    }

    static func p(_ c: CGPoint) -> String { "\(Int(c.x)) \(Int(c.y))" }

    static let longAnswer = [
        "## Export the search results as a PDF",
        "You can do it from this window in four steps:",
        "1. Type what you want in the **Search** field (it already says `invoice`).",
        "2. Click **Search**. The results list shows 3 invoices.",
        "3. Open the one you need, for example *invoice result 1*.",
        "4. Press `cmd+p`, then choose **Save as PDF** in the print dialog.",
        "### Good to know",
        "- The PDF keeps the result's links.",
        "- Large results take about 2 seconds to render.",
        "- Nothing is sent until you click **Send**.",
        "```",
        "File > Print... > PDF > Save as PDF",
        "```",
        "If you do not see **Save as PDF**, update macOS (Settings > General > Software Update) and try again.",
    ].joined(separator: "\\n")

    @MainActor
    static func shots() -> [(String, DrawShots.Scene)] {
        let f = field, s = search, r1 = result1, r2 = result2, snd = send
        return [
            ("box", .init(items: [item(#"box #2 "Click Search""#, element: s)])),
            ("circle", .init(items: [item(#"ellipse #4 "This one""#, element: r2),
                                     item("circle \(p(CGPoint(x: snd.midX, y: snd.midY))) 34 color=green")])),
            ("arrow", .init(items: [item(#"arrow \#(Int(snd.maxX + 150)) \#(Int(snd.minY - 90)) \#(Int(snd.maxX + 6)) \#(Int(snd.midY - 2)) "Send it""#),
                                    item(#"arrow #1 "Type here" color=blue"#, element: f)])),
            ("stroke", .init(items: [
                item("stroke \(Int(results.minX)) \(Int(results.maxY + 3)) \(Int(results.minX + 50)) \(Int(results.maxY + 6)) \(Int(results.minX + 110)) \(Int(results.maxY + 2)) \(Int(results.maxX + 4)) \(Int(results.maxY + 5))"),
                item("marker \(Int(r1.minX - 2)) \(Int(r1.midY)) \(Int(r1.width + 6)) 0"),
                item("line \(Int(r2.maxX + 20)) \(Int(r2.midY)) \(Int(r2.maxX + 120)) \(Int(r2.midY)) width=2 color=gray"),
            ])),
            ("pen-drawing", .init(items: [item("pen \(Int(f.minX + 6)) \(Int(f.maxY + 6)) 40 4 40 -3 40 4 40 -2 40 3 40 -2 speed=normal")],
                                  time: 0.22, companion: CGPoint(x: f.minX + 6 + 0.6 * 240, y: f.maxY + 7))),
            ("step", .init(items: [item(#"step 1 #1 "Type the name""#, element: f), item(#"step 2 #2 "Search""#, element: s),
                                   item(#"step 3 #3 "Open it""#, element: r1)])),
            ("label", .init(items: [item(#"label #1 "Your search term" icon=magnifyingglass"#, element: f),
                                    item(#"text \#(Int(results.maxX + 16)) \#(Int(results.midY)) "3 results" color=purple"#)])),
            ("pointer", .init(items: [item(#"label \#(Int(s.midX)) \#(Int(s.maxY + 34)) "Search here""#, start: 0)],
                              flight: (from: CGPoint(x: 120, y: 520), to: CGPoint(x: s.midX, y: s.midY), progress: 0.62))),
            ("card", .init(items: [item(#"card #5 "Sends to the whole team.\nCheck the recipient first." icon=exclamationmark.triangle.fill color=orange"#,
                                         element: snd)])),
            ("answer-short", .init(items: [item(#"answer "The **Search** button is right of the field. Type a name, then click it.""#)])),
            ("answer-long", .init(items: [item("answer #2 \"\(longAnswer)\"", element: s),
                                          item(#"step 1 #1"#, element: f), item(#"step 2 #2"#, element: s)])),
            ("draw-on", .init(items: [item(#"box #2 "Click Search""#, element: s), item(#"arrow #1 "Type here""#, element: f)], time: 0.2)),
            ("hover-close", .init(items: [item(#"box #2 "Click Search" @search"#, element: s)], hover: nil)),
            ("all-dark", .init(items: [item(#"step 1 #1 "Type the name""#, element: f), item(#"box #2 "Search""#, element: s),
                                       item(#"ellipse #4 "This one""#, element: r2), item(#"arrow #5 "Send it""#, element: snd),
                                       item("marker \(Int(r1.minX - 2)) \(Int(r1.midY)) \(Int(r1.width + 6)) 0 color=yellow"),
                                       item("answer \"## Two steps\\n1. Search\\n2. Send\"")], dark: true)),
            ("all-light", .init(items: [item(#"step 1 #1 "Type the name""#, element: f), item(#"box #2 "Search""#, element: s),
                                        item(#"ellipse #4 "This one""#, element: r2), item(#"arrow #5 "Send it""#, element: snd),
                                        item("marker \(Int(r1.minX - 2)) \(Int(r1.midY)) \(Int(r1.width + 6)) 0 color=yellow")])),
        ]
    }

    static func run(_ args: Args) {
        guard let out = args.options["out"] else { fail("draw-shots needs --out DIR") }
        let light = args.options["fixture"].flatMap { DrawShots.loadPNG(URL(fileURLWithPath: $0)) }
        let dark = args.options["fixture-dark"].flatMap { DrawShots.loadPNG(URL(fileURLWithPath: $0)) } ?? light
        _ = NSApplication.shared
        MainActor.assumeIsolated {
            for (name, var scene) in shots() {
                if name == "hover-close" { scene.hover = scene.items.first?.id }
                guard let img = DrawShots.scene(scene, fixture: scene.dark ? dark : light, size: size, windowOrigin: window) else {
                    fail("draw-shots: could not render \(name)")
                }
                let url = URL(fileURLWithPath: out).appendingPathComponent("draw-\(name).png")
                do { try DrawShots.writePNG(img, to: url) } catch { fail("draw-shots: \(error)") }
                print(url.path)
            }
        }
    }
}
