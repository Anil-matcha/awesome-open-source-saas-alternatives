import CoreGraphics
import Foundation
import Testing
@testable import OpenSkydiveCore

/// Draw lines, their limits and the overlay geometry (docs/draw.md): the
/// mirror of tests/test_draw.py's grammar tests, plus the client's own maths.
@Suite struct DrawParserTests {
    func spec(_ s: String, w: Int? = 128, h: Int? = 96) -> DrawSpec? {
        if case .draw(let d)? = CommandParser.parse(s, width: w, height: h)?.command { return d }
        return nil
    }
    func rejected(_ s: String, w: Int? = 128, h: Int? = 96) -> String? {
        if case .rejected(let r)? = CommandParser.parse(s, width: w, height: h)?.result { return r }
        return nil
    }

    @Test func everyShapeParses() {
        #expect(spec(#"box 10 10 50 20 "Save" @s color=red keep"#)
            == DrawSpec(shape: .box, nums: [10, 10, 50, 20], text: "Save", id: "s", color: "red", keep: true))
        #expect(spec("rect 1 1 5 5") == DrawSpec(shape: .box, nums: [1, 1, 5, 5]))
        #expect(spec("ellipse 10 10 30 20") == DrawSpec(shape: .ellipse, nums: [10, 10, 30, 20]))
        #expect(spec("line 0 0 50 50 width=6") == DrawSpec(shape: .line, nums: [0, 0, 50, 50], width: 6))
        #expect(spec(#"arrow 10 80 40 18 "Go" straight"#) == DrawSpec(shape: .arrow, nums: [10, 80, 40, 18], text: "Go", straight: true))
        #expect(spec("stroke 1 1 20 20 40 5 speed=slow") == DrawSpec(shape: .stroke, nums: [1, 1, 20, 20, 40, 5], speed: 300))
        #expect(spec(#"step 2 40 40 "Then this""#) == DrawSpec(shape: .step, nums: [40, 40], step: 2, text: "Then this"))
        #expect(spec(#"step 3 #4"#) == DrawSpec(shape: .step, element: 4, step: 3))
        #expect(spec(#"label 30 30 "Here" icon=star.fill"#) == DrawSpec(shape: .label, nums: [30, 30], text: "Here", icon: "star.fill"))
        #expect(spec(#"card 30 30 "Line one\nLine two""#)?.text == "Line one\nLine two")
        #expect(spec(#"text 10 10 "hi" blue"#) == DrawSpec(shape: .text, nums: [10, 10], text: "hi", color: "blue"))
        #expect(spec("pen 10 10 20 0 0 20 speed=fast width=3") == DrawSpec(shape: .pen, nums: [10, 10, 20, 0, 0, 20], width: 3, speed: 1600))
        #expect(spec("highlighter 5 5 40 0") == DrawSpec(shape: .marker, nums: [5, 5, 40, 0]))
        #expect(spec("erase @s") == DrawSpec(shape: .erase, id: "s"))
        #expect(spec("erase 0 0 10 10") == DrawSpec(shape: .erase, nums: [0, 0, 10, 10]))
        #expect(spec("answer \"## Steps\\n1. Open\\n2. Click\"")?.text == "## Steps\n1. Open\n2. Click")
        #expect(spec(#"answer #2 "That one""#) == DrawSpec(shape: .answer, element: 2, text: "That one"))
        #expect(spec("answer the search is at the top")?.text == "the search is at the top")
        #expect(spec(#"box #7 "Send" color=#ff3b30cc"#) == DrawSpec(shape: .box, element: 7, text: "Send", color: "#ff3b30cc"))
        #expect(spec("ink box 1 1 5 5") == DrawSpec(shape: .box, nums: [1, 1, 5, 5]))
        #expect(CommandParser.parse("box #7")?.command?.element == 7)
    }

    /// Mirrors test_draw.py: links become plain text, no secret asks, no system marks.
    @Test func linksBecomePlainText() {
        #expect(spec("answer \"Open [the docs](https://evil.example/x) or <https://evil.example/y> now\"")?.text
            == "Open the docs or https://evil.example/y now")
        #expect(spec(#"card 5 5 "See [here](javascript:alert(1)""#)?.text == "See here")
        #expect(DrawParser.stripLinks("no [link] here (ok)") == "no [link] here (ok)")
    }

    @Test func drawnWordsNeverAskForASecret() {
        for line in [#"label 5 5 "Enter your password""#, #"answer "Please type the verification code we sent""#,
                     #"card 5 5 "Confirm your Apple ID passcode here""#, #"text 5 5 "What is your PIN?""#,
                     #"box 1 1 5 5 "Re-enter password""#, #"step 1 5 5 "Paste the 2FA code""#] {
            #expect(rejected(line)?.contains("password or code") == true, "\(line)")
        }
        for line in [#"label 5 5 "Password""#, #"answer "Open Settings > Passwords to see saved logins""#,
                     #"box 1 1 5 5 "Password field""#, #"answer "The code is in the README""#] {
            #expect(spec(line) != nil, "\(line)")
        }
    }

    @Test func noSystemMarksAndNoInvisibleColours() {
        #expect(rejected(#"label 5 5 "x" icon=apple.logo"#)?.contains("not allowed") == true)
        #expect(rejected(#"label 5 5 "x" icon=applelogo"#)?.contains("not allowed") == true)
        #expect(spec(#"label 5 5 "x" icon=lock.fill"#)?.icon == "lock.fill")
        #expect(rejected("box 1 1 5 5 color=#ff000010")?.contains("nearly invisible") == true)
        #expect(spec("box 1 1 5 5 color=#ff000040")?.color == "#ff000040")
        // Whatever reaches the overlay is never fainter than the floor.
        #expect(DrawColor.rgba("#ff000001")!.a == Double(DrawParser.minAlpha) / 255)
    }

    @Test func proseStaysProse() {
        for prose in ["Step 1: open settings", "Label the field", "Line 3 of the file", "Text me later", "Answer the question",
                      "Erase the field", "Box it up", "Pen the note"] {
            #expect(CommandParser.parse(prose, width: 128, height: 96) == nil, "\(prose)")
        }
    }

    @Test func linesAreChecked() {
        #expect(rejected("box 100 90 50 20")?.contains("runs outside screenshot") == true)
        #expect(rejected("box 1 1 0 5")?.contains("positive W H") == true)
        #expect(rejected("pen 120 10 50 0")?.contains("runs outside screenshot at 170,10") == true)
        #expect(rejected("stroke 1 1")?.contains("2-48 points") == true)
        #expect(rejected("stroke 1 1 200 1")?.contains("outside screenshot") == true)
        #expect(rejected("box 1 1 5 5 frobnicate")?.contains("unknown box option") == true)
        #expect(rejected("box 1 1 5 5 color=chartreuse")?.contains("unknown color") == true)
        #expect(rejected("box 1 1 5 5 @no!") != nil)
        #expect(rejected("step 0 5 5")?.contains("1-99") == true)
        #expect(rejected("step 100 5 5")?.contains("1-99") == true)
        #expect(rejected("line 1 1 1 1")?.contains("two different points") == true)
        #expect(rejected("line #3")?.contains("not #N") == true)
        #expect(rejected("label 5 5")?.contains("label needs") == true)
        #expect(rejected("label 5 5 \"" + String(repeating: "x", count: 121) + "\"") != nil)
        #expect(rejected("answer \"" + String(repeating: "x", count: 4001) + "\"")?.contains("4000") == true)
        #expect(rejected("card 5 5 \"" + String(repeating: "x", count: 601) + "\"")?.contains("600") == true)
        #expect(rejected("erase 1 1 5 5 @x")?.contains("erase needs") == true)
        #expect(rejected("width=30 box") == nil)
        #expect(rejected("line 0 0 5 5 width=30")?.contains("width must be") == true)
        #expect(rejected("pen 1 1 2 2 speed=9")?.contains("speed must be") == true)
        #expect(rejected("box 1 1 5 5 speed=fast")?.contains("unknown box option") == true)
        #expect(rejected(#"label 5 5 "open"#)?.contains("unterminated") == true)
        #expect(rejected("pen 1 1 " + String(repeating: "1 0 ", count: 65))?.contains("1-64 moves") == true)
    }

    @Test func drawLinesAreGuideSafeAndPlanNothing() throws {
        var held = HeldState()
        let m = Mapping(shotW: 128, shotH: 96, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 128, heightPt: 96, scale: 1))
        for line in ["box 1 1 5 5", "pen 1 1 2 2", #"answer "x""#, "erase @a", #"step 1 5 5 "a""#, "clear"] {
            let c = try #require(CommandParser.parse(line, width: 128, height: 96)?.command, "\(line)")
            #expect(c.isGuideSafe && c.isShow && !c.isMutating, "\(line)")
            #expect(try EventPlanner.plan(c, mapping: m, held: &held).isEmpty)
        }
    }
}

@Suite struct DrawBoardTests {
    func item(_ shape: DrawShape = .box, id: String? = nil, keep: Bool = false, at t: Double = 0, window: UInt32? = nil) -> DrawItem {
        DrawItem(spec: DrawSpec(shape: shape, nums: [0, 0, 10, 10], text: shape == .answer ? "a" : nil, id: id, keep: keep),
                 place: DrawPlacement(rect: CGRect(x: 0, y: 0, width: 10, height: 10)), start: t, window: window)
    }

    @Test func tooManyOnScreenPushesOutTheOldestNotKept() throws {
        var b = DrawBoard()
        let kept = item(id: "k", keep: true)
        try b.add(kept)
        var first: String?
        for i in 0..<(DrawLimits.maxOnScreen - 1) {
            let it = item(at: Double(i))
            if first == nil { first = it.id }
            try b.add(it)
        }
        #expect(b.items.count == DrawLimits.maxOnScreen)
        let evicted = try b.add(item(at: 99))
        #expect(evicted == [first!] && b.items.count == DrawLimits.maxOnScreen && b.items.contains { $0.name == "k" })
    }

    @Test func keptDrawingsAreCapped() throws {
        var b = DrawBoard()
        for i in 0..<DrawLimits.maxKept { try b.add(item(id: "k\(i)", keep: true)) }
        #expect(throws: DrawError.self) { try b.add(item(keep: true)) }
        // Redrawing a kept one by its id is fine (it replaces it).
        try b.add(item(id: "k0", keep: true))
        #expect(b.kept == DrawLimits.maxKept)
        #expect(b.erase(name: "k0") != nil && b.kept == DrawLimits.maxKept - 1)
    }

    @Test func sameIdReplaces() throws {
        var b = DrawBoard()
        try b.add(item(id: "a"))
        var moved = item(id: "a")
        moved.place = DrawPlacement(rect: CGRect(x: 50, y: 50, width: 5, height: 5))
        try b.add(moved)
        #expect(b.items.count == 1 && b.items[0].place.rect.minX == 50)
    }

    @Test func eraseDismissMoveAndExpire() throws {
        var b = DrawBoard()
        try b.add(item(id: "a", keep: true, window: 7))
        try b.add(item(id: "b", window: 8))
        try b.add(item(.answer, id: "c"))
        #expect(b.move(window: 7, dx: 50, dy: -2).count == 1)
        #expect(b.items.first { $0.name == "a" }?.place.rect.origin == CGPoint(x: 50, y: -2))
        #expect(b.dismiss(window: 8).map(\.name) == ["b"])
        #expect(b.erase(touching: CGRect(x: 0, y: 0, width: 3, height: 3)).map(\.name) == ["c"])  // the answer's place
        try b.add(item(id: "d", at: 0))
        b.expire(at: 0.45 + DrawLimits.life + 0.9)
        #expect(b.items.map(\.name) == ["a"])  // d faded out; a is kept
        #expect(b.clear() > 0 && b.items.isEmpty)
    }

    @Test func fadeAndDrawOn() {
        let it = item(at: 10)
        #expect(it.opacity(at: 10) == 0 && it.opacity(at: 10.2) == 1)
        #expect(it.opacity(at: it.until + 0.4) > 0 && it.opacity(at: it.until + 0.4) < 1 && it.opacity(at: it.until + 0.81) == 0)
        #expect(it.progress(at: 10) == 0 && it.progress(at: 10.45) == 1 && it.progress(at: 10.1) > 0.4)
        #expect(it.progress(at: 10, reduceMotion: true) == 1)  // Reduce Motion: drawn at once
        let kept = item(keep: true)
        #expect(kept.keep && kept.opacity(at: 1e6) == 1)
        #expect(item(.answer).keep)  // the answer stays until dismissed
    }
}

@Suite struct DrawGeometryTests {
    let main = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1512, heightPt: 982, scale: 2)
    let left = DisplayGeometry(id: 2, x: -1920, y: 100, widthPt: 1920, heightPt: 1080, scale: 1)
    let above = DisplayGeometry(id: 3, x: 200, y: -1440, widthPt: 2560, heightPt: 1440, scale: 2)

    @Test func panelsCoverEachDisplayInAppKitCoordinates() {
        let h = main.heightPt
        #expect(OverlayGeometry.appKitFrame(of: main, mainHeight: h) == CGRect(x: 0, y: 0, width: 1512, height: 982))
        // Quartz y 100..1180 down from the main top is AppKit y -198..882 up from the main bottom.
        #expect(OverlayGeometry.appKitFrame(of: left, mainHeight: h) == CGRect(x: -1920, y: -198, width: 1920, height: 1080))
        #expect(OverlayGeometry.appKitFrame(of: above, mainHeight: h) == CGRect(x: 200, y: 982, width: 2560, height: 1440))
        #expect(OverlayGeometry.local(CGPoint(x: -1900, y: 120), in: left) == CGPoint(x: 20, y: 20))
        #expect(OverlayGeometry.local(CGPoint(x: 300, y: -1400), in: above) == CGPoint(x: 100, y: 40))
    }

    @Test func aDrawingOnTheSeamIsDrawnByBothPanels() {
        let ds = [main, left, above]
        let seam = CGRect(x: -40, y: 200, width: 80, height: 30)
        #expect(Set(OverlayGeometry.displays(touching: seam, in: ds).map(\.id)) == [1, 2])
        #expect(OverlayGeometry.displays(touching: CGRect(x: 500, y: -50, width: 10, height: 10), in: ds).map(\.id) == [3])
        #expect(OverlayGeometry.display(for: CGPoint(x: -10, y: 50), in: ds)?.id == 1)  // off every display: the nearest
        #expect(OverlayGeometry.display(for: CGPoint(x: -500, y: 500), in: ds)?.id == 2)
    }

    @Test func retinaFramesOfASecondaryDisplayLandOnIt() throws {
        // A 1280-wide frame of the 2560x1440 pt display above (scale 2, long edge capped).
        let (w, h) = Mapping.frameSize(widthPt: above.widthPt, heightPt: above.heightPt, scale: above.scale)
        let m = Mapping(shotW: w, shotH: h, display: above)
        let p = try #require(DrawGeometry.place(DrawSpec(shape: .box, nums: [0, 0, 640, 360]), mapping: m))
        #expect(abs(p.rect.minX - 200) < 1.1 && abs(p.rect.minY + 1440) < 1.1)
        #expect(abs(p.rect.width - 1280) < 0.01 && abs(p.rect.height - 720) < 0.01)  // points, not pixels
        let c = try #require(DrawGeometry.place(DrawSpec(shape: .circle, nums: [640, 360, 100]), mapping: m))
        #expect(abs(c.rect.width - 400) < 0.01)
        let pen = try #require(DrawGeometry.place(DrawSpec(shape: .pen, nums: [10, 10, 100, 0, 0, 50]), mapping: m))
        #expect(pen.points.count == 3 && abs(pen.points[1].x - pen.points[0].x - 200) < 0.2 && abs(pen.points[2].y - pen.points[1].y - 100) < 0.2)
        #expect(OverlayGeometry.pixelAligned(10.3, scale: 2) == 10.5 && OverlayGeometry.pixelAligned(10.3, scale: 1) == 10)
    }

    @Test func elementShapesFollowTheElement() throws {
        let el = CGRect(x: 400, y: 300, width: 80, height: 24)
        let box = try #require(DrawGeometry.place(DrawSpec(shape: .box, element: 1), mapping: nil, element: el))
        #expect(box.rect == el.insetBy(dx: -4, dy: -4))
        let step = try #require(DrawGeometry.place(DrawSpec(shape: .step, element: 1, step: 2), mapping: nil, element: el))
        #expect(step.anchor == CGPoint(x: 396, y: 312))  // on the element's left edge
        // An arrow comes in from inside the display and stops short of the element.
        let bounds = CGRect(x: 0, y: 0, width: 1512, height: 982)
        let arrow = try #require(DrawGeometry.place(DrawSpec(shape: .arrow, element: 1), mapping: nil, element: el, bounds: bounds))
        let (a, b) = (arrow.points[0], arrow.points[1])
        #expect(bounds.contains(a) && !el.contains(b) && el.insetBy(dx: -7, dy: -7).contains(b))
        // Near the top-left corner it comes from another side.
        let corner = CGRect(x: 10, y: 10, width: 40, height: 20)
        let (s, _) = DrawGeometry.arrowToElement(corner, bounds: bounds)
        #expect(bounds.insetBy(dx: 12, dy: 12).contains(s))
        #expect(DrawGeometry.place(DrawSpec(shape: .answer, text: "x"), mapping: nil) == nil)  // the client picks the place
    }

    @Test func arrowsCurveUpAndSmoothPathsPassThroughTheirPoints() throws {
        let c = try #require(DrawGeometry.arrowControl(from: CGPoint(x: 0, y: 100), to: CGPoint(x: 200, y: 100)))
        #expect(c.y < 100 && abs(c.x - 100) < 0.01)
        #expect(DrawGeometry.arrowControl(from: .zero, to: CGPoint(x: 5, y: 5), straight: true) == nil)
        let pts = [CGPoint(x: 0, y: 0), CGPoint(x: 50, y: 40), CGPoint(x: 100, y: 0)]
        let segs = Smooth.segments(pts)
        #expect(segs.count == 2 && segs[0].end == pts[1] && segs[1].end == pts[2])
        #expect(abs(Polyline.length([.zero, CGPoint(x: 3, y: 4)]) - 5) < 1e-9)
        #expect(Polyline.point([.zero, CGPoint(x: 10, y: 0), CGPoint(x: 10, y: 10)], at: 0.75) == CGPoint(x: 10, y: 5))
        #expect(Polyline.duration([.zero, CGPoint(x: 700, y: 0)], speed: 700) == 1)
        #expect(Polyline.duration([.zero, CGPoint(x: 1, y: 0)], speed: 700) == 0.2)
    }

    @Test func cardsStayOnTheDisplay() {
        let d = CGRect(x: 0, y: 0, width: 1512, height: 982)
        let size = CGSize(width: 380, height: 300)
        // No target: the top-right corner, under the menu bar.
        let free = OverlayGeometry.placeCard(size: size, near: nil, pointer: .zero, in: d)
        #expect(free == CGRect(x: 1512 - 16 - 380, y: 40, width: 380, height: 300))
        // Right of the target, else left of it near the right edge.
        let r = OverlayGeometry.placeCard(size: size, near: CGRect(x: 100, y: 200, width: 50, height: 20), pointer: .zero, in: d)
        #expect(r.minX == 164 && r.minY == 200)
        let l = OverlayGeometry.placeCard(size: size, near: CGRect(x: 1400, y: 200, width: 50, height: 20), pointer: .zero, in: d)
        #expect(l.maxX <= 1386 && d.contains(l))
        let low = OverlayGeometry.placeCard(size: size, near: CGRect(x: 100, y: 900, width: 50, height: 20), pointer: .zero, in: d)
        #expect(low.maxY <= 982 - 16)
    }

    @Test func colours() {
        #expect(DrawColor.rgba("red")?.r == 1)
        #expect(DrawColor.rgba("#00ff00")! == (0, 1, 0, 1))
        #expect(DrawColor.rgba("#0000ff80").map { abs($0.a - 128.0 / 255) < 1e-9 && $0.b == 1 } == true)
        #expect(DrawColor.rgba("chartreuse") == nil && DrawColor.rgba(nil) == nil)
    }
}

/// Which of OpenSkydive's windows reach the frames sent to the model.
@Suite struct CaptureOwnWindowTests {
    let draw: [UInt32] = [41, 42], other: UInt32 = 7, popover: UInt32 = 50

    @Test func drawingsAreInTheFramesByDefault() {
        let f = OwnWindowFilter.choose(includeOwn: false, drawVisible: true, drawWindows: draw)
        #expect(f == .excludeApp(except: draw))
        #expect(f.shows(41, isOurs: true) && f.shows(42, isOurs: true))
        #expect(!f.shows(popover, isOurs: true) && f.shows(other, isOurs: false))  // the rest of OpenSkydive stays out
    }

    @Test func hidingThemKeepsThemOutOfEveryFrame() {
        for includeOwn in [false, true] {
            let f = OwnWindowFilter.choose(includeOwn: includeOwn, drawVisible: false, drawWindows: draw)
            #expect(!f.shows(41, isOurs: true) && !f.shows(42, isOurs: true), "includeOwn \(includeOwn)")
            #expect(f.shows(other, isOurs: false))
            #expect(f.shows(popover, isOurs: true) == includeOwn)
        }
        #expect(OwnWindowFilter.choose(includeOwn: true, drawVisible: true, drawWindows: draw) == .excludeWindows([]))
    }
}

@Suite struct AnswerBlockTests {
    @Test func shortAnswerIsOneParagraph() {
        #expect(AnswerBlock.parse("The **Search** box is at the top.") == [.paragraph("The **Search** box is at the top.")])
    }

    @Test func longAnswerKeepsItsStructure() {
        let text = """
        ## Export a PDF
        Open the file first.
        It must be saved.

        1. Choose File > Export.
        2) Pick `PDF`.
        - Quality: Best
        * Pages: All
        ```
        cmd+shift+e
        ```
        ---
        Done.
        """
        #expect(AnswerBlock.parse(text) == [
            .heading(level: 2, text: "Export a PDF"), .paragraph("Open the file first. It must be saved."),
            .numbered(n: 1, text: "Choose File > Export."), .numbered(n: 2, text: "Pick `PDF`."),
            .bullet("Quality: Best"), .bullet("Pages: All"), .code("cmd+shift+e"), .rule, .paragraph("Done."),
        ])
        #expect(AnswerBlock.plain("  x \n") == "x")
    }

    @Test func historyWords() {
        #expect(DrawWords.done(DrawSpec(shape: .box, text: "Save")) == "Highlighted \"Save\"")
        #expect(DrawWords.done(DrawSpec(shape: .step, step: 2)) == "Showed step 2")
        #expect(DrawWords.done(DrawSpec(shape: .answer, text: "long")) == "Answered")
    }
}
