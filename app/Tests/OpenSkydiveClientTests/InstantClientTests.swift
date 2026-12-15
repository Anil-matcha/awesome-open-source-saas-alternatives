import CoreGraphics
import Foundation
import Testing
@testable import OpenSkydiveClient
@testable import OpenSkydiveCore

/// Instant commands and pointer tolerance on the client. Offline: nothing is
/// opened, posted or captured (`performOpen` is replaced).
@Suite struct InstantClientTests {
    final class Opens { var calls: [(OpenTarget, Bool)] = [] }

    func executor(_ mode: InputMode, target: String? = nil, opens: Opens) -> Executor {
        let e = Executor(mode: mode, targetApp: target)
        e.resolveOpen = { name in
            switch name.lowercased() {
            case "safari": return .app(path: "/Applications/Safari.app")
            case "fixtureapp": return .app(path: "/tmp/FixtureApp.app")
            case "downloads": return .folder(path: "/Homes/me/Downloads")
            default: return nil
            }
        }
        e.performOpen = { t, activate in
            opens.calls.append((t, activate))
            return nil
        }
        return e
    }

    @Test func openFollowsTheMode() {
        let opens = Opens()
        // Dry-run resolves and reports, opens nothing.
        var out = executor(.dryRun, opens: opens).execute(.open(target: "Safari"), mapping: nil)
        #expect(out.ok && out.via == "dry-run" && out.observed["open"] == "app" && out.planned.isEmpty)
        #expect(opens.calls.isEmpty)
        // Background opens without bringing it forward; drive brings it forward.
        out = executor(.background, opens: opens).execute(.open(target: "Safari"), mapping: nil)
        #expect(out.ok && out.via == "workspace")
        out = executor(.drive, opens: opens).execute(.open(target: "downloads"), mapping: nil)
        #expect(out.ok && out.observed["open"] == "folder")
        #expect(opens.calls.map(\.1) == [false, true])
        // Not found, in every mode, and no event is ever posted (Guide refuses
        // before it even looks the name up).
        for mode in InputMode.allCases {
            let e = executor(mode, opens: opens)
            let miss = e.execute(.open(target: "Nonexistent"), mapping: nil)
            #expect(!miss.ok && miss.error == (mode == .guide ? Executor.guideRefusal : "open_not_found") && e.postedCount == 0)
        }
        #expect(opens.calls.count == 2)
    }

    /// Background mode stopped on step 1 with `no_target_app`: `open "Safari"`
    /// opened it without bringing it forward, and the next key had nowhere to
    /// go. The app just opened now receives keys and typing.
    @Test func afterABackgroundOpenKeysGoToThatApp() {
        let opens = Opens()
        let e = executor(.background, opens: opens)
        e.runningPID = { $0 == "/Applications/Safari.app" ? 4242 : nil }
        #expect(e.lastPID == nil)
        #expect(e.execute(.open(target: "Safari"), mapping: nil).ok)
        #expect(e.lastPID == 4242 && e.targetPID(at: nil) == 4242)
        // A folder opens in Finder and names no app to type into.
        #expect(e.execute(.open(target: "downloads"), mapping: nil).ok)
        #expect(e.lastPID == 4242)
        // An app that is not running yet (still launching) changes nothing.
        e.runningPID = { _ in nil }
        #expect(e.execute(.open(target: "Safari"), mapping: nil).ok && e.lastPID == 4242)
        // Dry-run and drive never retarget this way.
        for mode in [InputMode.dryRun, .drive] {
            let other = executor(mode, opens: opens)
            other.runningPID = { _ in 4242 }
            #expect(other.execute(.open(target: "Safari"), mapping: nil).ok && other.lastPID == nil)
        }
    }

    /// Demo parity: "take a screenshot of just the board, now paste that under
    /// the poem". `copy X Y W H` puts the picture the brain cut from the frame
    /// on the clipboard; nothing else is posted.
    @Test func copyPutsThePictureOnTheClipboardOnlyWhenActing() {
        let png = Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3])
        #expect(CommandParser.parse("copy 10 20 300 200", width: 1280, height: 800)?.command == .copyRegion(x: 10, y: 20, w: 300, h: 200))
        for bad in ["copy 10 20 4 200", "copy 10 20", "copy 5000 20 300 200"] {
            #expect(CommandParser.parse(bad, width: 1280, height: 800)?.command == nil, "\(bad)")
        }
        let cmd = Command.copyRegion(x: 10, y: 20, w: 300, h: 200)
        #expect(cmd.isMutating && !cmd.isGuideSafe && !cmd.isShow && cmd.point == nil)
        for mode in InputMode.allCases {
            let e = Executor(mode: mode, targetApp: nil)
            var written: [Data] = []
            e.writeClipboard = { written.append($0); return true }
            let out = e.copyPicture(png)
            switch mode {
            case .guide:
                #expect(!out.ok && out.error == Executor.guideRefusal && written.isEmpty)
            case .dryRun:
                #expect(out.ok && out.via == "dry-run" && written.isEmpty)
            case .background, .drive:
                #expect(out.ok && out.via == "clipboard" && written == [png])
            }
            #expect(e.postedCount == 0)
            // No picture, or something that is not a PNG, never touches the clipboard.
            if mode != .guide {
                #expect(e.copyPicture(nil).error == "bad_command: copy came without a picture")
                #expect(e.copyPicture(Data("<html>".utf8)).error == "bad_command: copy came without a picture")
                #expect(e.execute(cmd, mapping: nil).ok == false)
            }
            #expect(written.count <= 1)
        }
        let failing = Executor(mode: .background, targetApp: nil)
        failing.writeClipboard = { _ in false }
        #expect(failing.copyPicture(png).error == "copy_failed")
        // The wire command carries the picture.
        let wire = try? JSONDecoder().decode(WireCommand.self, from: Data(#"{"cmd_id":"c_1","line":"copy 1 2 30 40","image":{"png":"iVBORw0KGgo=","width":30,"height":40}}"#.utf8))
        #expect(wire?.image?.png == "iVBORw0KGgo=" && wire?.image?.width == 30)
    }

    @Test func aTargetAppSessionOpensOnlyItsTarget() {
        let opens = Opens()
        let e = executor(.drive, target: "FixtureApp", opens: opens)
        #expect(e.execute(.open(target: "Safari"), mapping: nil).error == "off_target_app")
        #expect(e.execute(.open(target: "downloads"), mapping: nil).error == "off_target_app")
        #expect(e.execute(.open(target: "FixtureApp"), mapping: nil).ok)
        #expect(opens.calls.count == 1)
    }

    @Test func instantLinesParseOnTheClient() {
        // The lines src/openskydive/instant.py sends.
        for line in ["scroll 64 48 0 360", "press control+tab", "press control+shift+tab", "press cmd+=", "press cmd+-",
                     "press cmd+t", "click 20 20", "click 20 20 right", "double 20 20", "type \"hi\"", "open \"Safari\""] {
            #expect(CommandParser.parse(line, width: 128, height: 96)?.command != nil, "\(line)")
        }
        // Dry-run plans the scroll as OS events without posting any.
        let e = Executor(mode: .dryRun)
        let m = Mapping(shotW: 128, shotH: 96, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 64, heightPt: 48, scale: 2))
        let t0 = Date()
        let out = e.execute(CommandParser.parse("scroll 64 48 0 360")!.command!, mapping: m)
        #expect(out.ok && out.planned.contains { $0.kind == .scroll && $0.dy == -9 })
        #expect(Date().timeIntervalSince(t0) < 0.05)
    }

    @Test func takeoverUsesTheToleranceInDriveAndDryRunOnly() {
        var c = SessionConfig()
        #expect(c.pointerTolerance == .standard && c.takeoverTolerance == .standard)
        c.pointerTolerance = .assistive
        for (mode, want) in [(InputMode.drive, PointerTolerance.assistive), (.dryRun, .assistive), (.background, .standard)] {
            c.mode = mode
            #expect(c.takeoverTolerance == want)
        }
        let tap = UserInputTap(clock: SessionClock())
        tap.agentBusy = { true }
        tap.tolerance = .assistive
        #expect(tap.arbiter.minTravel == 48 && tap.arbiter.moveWindow == 0.5)
        tap.tolerance = .standard
        #expect(tap.arbiter.minTravel == 0 && tap.arbiter.moveWindow == 0.25 && tap.arbiter.moveThreshold == 3)
    }

    @Test func tapReadsThePointerLocation() {
        // A synthetic CGEvent, never posted.
        let ev = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: CGPoint(x: 120, y: 80), mouseButton: .left)!
        let o = UserInputTap.observe(.mouseMoved, ev, time: 1)
        #expect(o?.kind == .mouseMove && o?.x == 120 && o?.y == 80)
        let key = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true)!
        #expect(UserInputTap.observe(.keyDown, key, time: 1)?.x == nil)
    }
}
