import CoreGraphics
import Foundation
import Testing
@testable import OpenSkydiveClient
@testable import OpenSkydiveCore

/// An approved pointer action runs as soon as its target checks out; the
/// companion flies alongside instead of holding the action until it lands (#70).
/// Offline: dry-run records the click and posts nothing, and the overlay is never shown.
@Suite(.serialized) struct FlightDispatchTests {
    static let display = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1512, heightPt: 982, scale: 1)

    func waitUntil(_ timeout: Double = 2, _ cond: () -> Bool) async {
        let end = Date().addingTimeInterval(timeout)
        while !cond() && Date() < end { try? await Task.sleep(nanoseconds: 5_000_000) }
    }

    func session() -> (ClientSession, OverlayController) {
        var cfg = SessionConfig()
        cfg.mode = .dryRun
        cfg.captureEnabled = false
        let overlay = OverlayController()
        let s = ClientSession(config: cfg, overlay: overlay)
        let m = Mapping(shotW: 1512, shotH: 982, display: Self.display)
        s.frames[1] = m
        s.latest = m
        return (s, overlay)
    }

    @MainActor @Test func clickRunsWhileTheCompanionIsStillFlying() async throws {
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        var done: [(line: String, out: ExecOutcome, flying: Bool)] = []
        s.events.commandDone = { c, out in done.append((c.line, out, overlay.model.flight != nil)) }

        let gate = DispatchSemaphore(value: 0)
        let workerStarted = DispatchSemaphore(value: 0)
        defer { gate.signal() }
        s.work.async {
            workerStarted.signal()
            gate.wait()
        }
        #expect(workerStarted.wait(timeout: DispatchTime.now() + .seconds(1)) == .success)

        let ready = BuddyModel.now
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        // A later executor item can finish only after the click was dispatched.
        var markerReached = false
        s.work.async { DispatchQueue.main.async { markerReached = true } }
        let lands = overlay.model.flight.map { $0.startTime + $0.duration } ?? ready + 0.15
        gate.signal()
        await waitUntil { markerReached }
        #expect(!done.isEmpty, "the later executor item ran before the click finished")

        let first = try #require(done.first)
        #expect(first.out.ok && first.out.via == "dry-run")
        #expect(first.flying || Theme.Motion.reduce)
        #expect(first.out.planned.filter { $0.kind == .mouseDown }.count == 1)
        #expect(s.executor.postedCount == 0)

        // The landing (and its ripple) runs nothing a second time.
        overlay.model.advance(pointer: .zero, now: lands + 0.2)
        try await Task.sleep(nanoseconds: 50_000_000)
        #expect(overlay.model.flight == nil)
        #expect(done.count == 1 && s.executor.postedCount == 0)
    }

    @MainActor @Test func elementActionRunsWhileTheCompanionIsStillFlying() async throws {
        let (s, overlay) = session()
        var info = AXElementInfo(role: "AXButton", title: "Send", x: 880, y: 490, w: 40, h: 20)
        info.n = 1
        // launchd's pid: with no target app, dry-run refuses it before any AX read.
        let snap = ElementSnapshot(role: "AXButton", name: "Send", frame: [880, 490, 40, 20], enabled: true, pid: 1)
        let table = s.tables.add([ElementEntry(info: info, actionable: true, snapshot: snap, ref: AXNode.application(pid: 1))])
        var done: [(out: ExecOutcome, flying: Bool)] = []
        s.events.commandDone = { _, out in done.append((out, overlay.model.flight != nil)) }
        s.queue = [WireCommand(cmdID: "c1", line: "press #1", frameSeq: 1, mode: "dry-run",
                               element: .init(table: table, n: 1))]
        s.pump()
        await waitUntil { !done.isEmpty }
        let first = try #require(done.first)
        // The executor's answer comes back while the Drop is still on its way.
        #expect(first.out.error == "no_target_app")
        #expect(first.flying || Theme.Motion.reduce)
        #expect(s.executor.postedCount == 0)
    }

    @MainActor @Test func stopBeforeTheActionReportsCancelsIt() async throws {
        let (s, overlay) = session()
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        s.userStop()  // same main-queue turn: the result can no longer be reported
        overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)
        try await Task.sleep(nanoseconds: 100_000_000)
        #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty)
    }

    /// Events the dry-run executor recorded: what a real run would have posted.
    func recorded(_ s: ClientSession) -> [OSEvent] {
        (s.simulation.poster as? RecordingPoster)?.log.map(\.0) ?? []
    }

    /// The user stops while the approved click still waits on the executor
    /// queue: the click itself never runs, not just its result.
    @MainActor @Test func stopWhileTheActionIsQueuedPostsNothing() async throws {
        let (s, overlay) = session()
        overlay.model.advance(pointer: .zero)
        var done = 0
        s.events.commandDone = { _, _ in done += 1 }
        // Hold the executor queue so the stop arrives before the click runs.
        let gate = DispatchSemaphore(value: 0)
        s.work.async { gate.wait() }
        s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
        s.pump()
        DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(50)) { gate.signal() }
        s.userStop()  // waits on the executor queue, so the queued click runs after the stop
        overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)  // the flight lands
        try await Task.sleep(nanoseconds: 100_000_000)
        #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty)
        #expect(recorded(s).isEmpty)
        #expect(s.executor.postedCount == 0)
    }

    /// Every stop path drops a click still waiting on the executor queue, not
    /// only the Stop button: Esc twice, a takeover with the mouse or keyboard,
    /// and a spoken "stop" (the brain answers it with the Paused label).
    @MainActor @Test func everyStopPathDropsTheQueuedAction() async throws {
        let paths: [(String, (ClientSession) -> Void)] = [
            ("Esc twice", { $0.userInput(.killAll) }),
            ("takeover", { $0.userInput(.interrupt) }),
            ("spoken stop", {
                $0.handle(Envelope(type: EventType.labelUpdated, ts: 0, data: ["label": .string("Paused")]))
            }),
        ]
        for (name, stop) in paths {
            let (s, overlay) = session()
            overlay.model.advance(pointer: .zero)
            var done = 0
            s.events.commandDone = { _, _ in done += 1 }
            let gate = DispatchSemaphore(value: 0)
            s.work.async { gate.wait() }
            s.queue = [WireCommand(cmdID: "c1", line: "click 900 500", frameSeq: 1, mode: "dry-run")]
            s.pump()
            DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(50)) { gate.signal() }
            stop(s)
            overlay.model.advance(pointer: .zero, now: BuddyModel.now + 2)
            try await Task.sleep(nanoseconds: 100_000_000)
            #expect(done == 0 && s.inFlight == nil && s.queue.isEmpty, "\(name)")
            #expect(recorded(s).isEmpty, "\(name)")
            #expect(s.executor.postedCount == 0, "\(name)")
        }
    }
}
