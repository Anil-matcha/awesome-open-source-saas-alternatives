import AppKit
import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import OpenSkydiveClient
@testable import OpenSkydiveCore

/// Guide end to end, dry: FixtureApp asks "where do I search". The real brain
/// (fake provider, no model, no key) gets a frame and FixtureApp's real
/// element table from the real client in Guide mode; the scripted answer says
/// a line, points at the search field's pixels and tries a click. The overlay
/// must land on the search field with the label, the click must never reach
/// the client, and FixtureApp must be untouched.
///
/// The frame is synthetic (like KeysEndToEndTests), so this runs while
/// FixtureApp has no on-screen window (another app in full screen); the
/// element table, the re-read before pointing and the overlay are real.
/// app/scripts/e2e_guide.sh runs the same flow with real screen capture.
/// Opt in (it opens FixtureApp in the background, never activated):
///
///   OPENSKYDIVE_CONFIG=debug app/scripts/bundle.sh
///   OPENSKYDIVE_E2E_GUIDE=1 app/scripts/test.sh --filter GuideEndToEndTests
@Suite(.serialized) struct GuideEndToEndTests {
    static let env = ProcessInfo.processInfo.environment
    static let root = BrainProcessTests.root
    static let fixture = root + "/app/build/FixtureApp.app"
    static var enabled: Bool {
        env["OPENSKYDIVE_E2E_GUIDE"] == "1" && BrainProcessTests.hasVenv && FileManager.default.fileExists(atPath: fixture)
            && AXIsProcessTrusted()
    }

    func scratch(_ name: String) -> URL {
        let dir = URL(fileURLWithPath: Self.root).appendingPathComponent(".scratch/e2e-guide-swift")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent(name)
    }

    func run(_ path: String, _ args: [String]) throws {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = args
        try p.run()
        p.waitUntilExit()
    }

    /// FixtureApp's process and its window in global points.
    func launchFixture() async throws -> (NSRunningApplication, CGRect) {
        try run("/usr/bin/pkill", ["-x", "FixtureApp"])
        try run("/usr/bin/open", ["-g", "-n", Self.fixture])
        for _ in 0..<50 {
            try await Task.sleep(nanoseconds: 100_000_000)
            guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: "ai.openskydive.fixture").first else { continue }
            let info = (CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]]) ?? []
            let rows = info.filter { ($0[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == app.processIdentifier
                && ($0[kCGWindowLayer as String] as? NSNumber)?.intValue == 0 }
            if let b = rows.first?[kCGWindowBounds as String] as? [String: CGFloat], (b["Width"] ?? 0) > 100 {
                return (app, CGRect(x: b["X"] ?? 0, y: b["Y"] ?? 0, width: b["Width"] ?? 0, height: b["Height"] ?? 0))
            }
        }
        throw CocoaError(.featureUnsupported)
    }

    func jpeg(width: Int, height: Int) throws -> Data {
        let ctx = try #require(CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
                                         space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        ctx.setFillColor(CGColor(gray: 0.93, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
        let image = try #require(ctx.makeImage())
        let out = NSMutableData()
        let dest = try #require(CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(dest, image, nil)
        #expect(CGImageDestinationFinalize(dest))
        return out as Data
    }

    func startBrain(port: Int, script: URL) throws -> Process {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: BrainProcessTests.venvPython)
        p.arguments = ["-c", "import sys; from openskydive.cli import main; sys.exit(main())",
                       "serve", "--port", String(port), "--provider", "fake:scripted", "--decider", "local"]
        var env = Self.env.filter { !$0.key.hasSuffix("_API_KEY") }  // no key reaches this brain
        env["PYTHONPATH"] = Self.root + "/src"
        env["OPENSKYDIVE_FAKE_SCRIPT_FILE"] = script.path
        p.environment = env
        let log = scratch("brain.log")
        FileManager.default.createFile(atPath: log.path, contents: nil)
        let h = try FileHandle(forWritingTo: log)
        p.standardOutput = h
        p.standardError = h
        try p.run()
        return p
    }

    func waitUntil(_ timeout: Double, _ cond: () -> Bool) async {
        let end = Date().addingTimeInterval(timeout)
        while !cond() && Date() < end { try? await Task.sleep(nanoseconds: 20_000_000) }
    }

    @MainActor @Test(.enabled(if: GuideEndToEndTests.enabled)) func whereDoISearchPointsAtTheSearchField() async throws {
        let (app, window) = try await launchFixture()
        defer { app.terminate() }
        // A frame the size a 2x crop of FixtureApp's window would have.
        let region = DisplayGeometry(id: CGMainDisplayID(), x: window.minX, y: window.minY, widthPt: window.width,
                                     heightPt: window.height, scale: 2)
        let mapping = Mapping(shotW: Int(window.width * 2), shotH: Int(window.height * 2), display: region)
        // A just-launched app builds its accessibility tree a moment after its window.
        var (entries, truncated) = ElementReader.table(of: app, mapping: mapping)
        for _ in 0..<50 where !entries.contains(where: { $0.info.id == "search-field" }) {
            try await Task.sleep(nanoseconds: 100_000_000)
            (entries, truncated) = ElementReader.table(of: app, mapping: mapping)
        }
        let field = try #require(entries.first { $0.info.id == "search-field" }, "FixtureApp's element table: \(entries.map(\.info))")
        let valueBefore = field.ref.value ?? ""

        // The planner's answer: pixels a little off the field's centre, then a click Guide must refuse.
        let fx = field.info.x + field.info.w / 2 + 6, fy = field.info.y + field.info.h / 2 + 1
        let script = scratch("script.txt")
        try """
        say "Type what you want to find in the search box at the top."
        point \(fx) \(fy) "Search here"
        click \(fx) \(fy)
        type "Jev"

        """.write(to: script, atomically: true, encoding: .utf8)
        let port = BrainProcessTests().freePort()
        let brain = try startBrain(port: port, script: script)
        defer { brain.terminate() }
        await waitUntil(15) { BrainProcess.listening(host: "127.0.0.1", port: port) }
        #expect(BrainProcess.listening(host: "127.0.0.1", port: port))

        var cfg = SessionConfig()
        cfg.brainURL = URL(string: "ws://127.0.0.1:\(port)/v1/session")!
        cfg.mode = .guide
        cfg.targetApp = "FixtureApp"
        cfg.captureEnabled = false  // the synthetic frame below stands in for capture
        let overlay = OverlayController()  // never shown: no window, the model still flies
        let s = ClientSession(config: cfg, overlay: overlay)
        let speech = FakeSpeech()
        s.speaker = speech
        var connected = false, finished = false
        var lines: [(String, ExecOutcome)] = []
        var marks: [GuideMark] = []
        s.events.connected = { _ in connected = true }
        s.events.commandDone = { c, out in lines.append((c.line, out)) }
        s.events.guide = { marks.append($0) }
        s.events.task = { t in if t.state == "done" || t.state == "stopped" { finished = true } }
        s.start()
        defer { s.close() }
        await waitUntil(5) { connected }
        #expect(connected)

        let w = mapping.shotW, h = mapping.shotH
        s.sendFrame(CapturedFrame(jpeg: try jpeg(width: w, height: h), seq: 1, ts: s.clock.now(), width: w, height: h,
                                  display: region, changedRect: [0, 0, w, h], cropped: true, windows: 1))
        s.publishTable(seq: 1, mapping: mapping, entries: entries, truncated: truncated)
        try await Task.sleep(nanoseconds: 200_000_000)
        s.sendText("where do I search")
        await waitUntil(15) { finished }
        #expect(finished)

        // Spoken, through the fake TTS.
        #expect(speech.spoken == ["Type what you want to find in the search box at the top."])
        // Two lines reached the client: the answer and the point, snapped to the field's element.
        let sent = lines.map(\.0)
        let n = try #require(entries.first { $0.info.id == "search-field" }?.info.n)
        #expect(sent == [#"say "Type what you want to find in the search box at the top.""#, "point #\(n) \"Search here\""], "\(sent)")
        let point = try #require(lines.last?.1)
        #expect(point.ok && point.via == "overlay" && point.observed["id"] == "search-field")
        #expect(!sent.contains { $0.hasPrefix("click") || $0.hasPrefix("type") })  // refused in the brain
        #expect(s.executor.postedCount == 0)

        // The overlay lands on the field (its frame read again just now), with the label.
        let mark = try #require(marks.first)
        let frame = CGRect(x: field.snapshot.frame[0], y: field.snapshot.frame[1], width: field.snapshot.frame[2], height: field.snapshot.frame[3])
        #expect(mark.kind == "point" && mark.label == "Search here" && mark.rect == frame)
        let center = try #require(mark.point)
        #expect(abs(center.x - frame.midX) < 0.5 && abs(center.y - frame.midY) < 0.5)
        overlay.model.advance(pointer: .zero, now: BuddyModel.now + 1.5)
        let tip = overlay.model.pose.tip
        #expect(abs(tip.x - center.x) < 1 && abs(tip.y - center.y) < 1, "landed at \(tip), field centre \(center)")
        #expect(overlay.model.ink.contains { $0.shape == "label" && $0.text == "Search here" })
        print("guide e2e: field \(frame), overlay landed at \(tip), label \"Search here\", lines \(sent)")

        // FixtureApp is untouched.
        #expect((field.ref.value ?? "") == valueBefore)
    }
}
