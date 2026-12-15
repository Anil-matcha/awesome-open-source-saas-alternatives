import AppKit
import OpenSkydiveClient
import OpenSkydiveCore

/// Local, brain-free commands: read the AX tree, locate elements, run lines.
enum Probe {
    static func app(_ name: String) -> NSRunningApplication {
        guard let a = Apps.find(name) else { fail("app '\(name)' is not running") }
        return a
    }

    static func node(app name: String, id: String) -> AXNode {
        let root = AXNode.application(pid: app(name).processIdentifier)
        let match: (AXNode) -> Bool = { $0.identifier == id || ($0.title == id && !$0.title.isEmpty) }
        // An app can take a moment to answer AX after launch: retry for 3 s.
        for _ in 0..<15 {
            if let n = windows(of: root).lazy.compactMap({ $0.first(where: match) }).first { return n }
            usleep(200_000)
        }
        fail("no element '\(id)' in \(name)")
    }

    /// AXWindows, else window-role children (some apps only expose the latter).
    static func windows(of root: AXNode) -> [AXNode] { root.allWindows }

    static func dump(app name: String, depth: Int) {
        let root = AXNode.application(pid: app(name).processIdentifier)
        func walk(_ n: AXNode, _ d: Int) {
            let f = n.frame.map { String(format: " @%.0f,%.0f %.0fx%.0f", $0.minX, $0.minY, $0.width, $0.height) } ?? ""
            let id = n.identifier.isEmpty ? "" : " #\(n.identifier)"
            print(String(repeating: "  ", count: d) + n.description + id + f)
            if d < depth { for c in n.children { walk(c, d + 1) } }
        }
        // Windows only: the menu bar holds system menus (recent items etc.).
        print(root.description)
        let wins = windows(of: root)
        if wins.isEmpty { print("  (no AX windows)") }
        for w in wins { walk(w, 1) }
    }

    /// Element center in frame pixels for the display that holds it. With
    /// `appFrame`, in the pixels of a frame cropped to the app's windows (what
    /// `openskydive-client connect --target-app` sends by default).
    static func locate(app name: String, id: String, appFrame: Bool = false) -> (x: Int, y: Int, mapping: Mapping) {
        let n = node(app: name, id: id)
        guard let f = n.frame else { fail("element '\(id)' has no frame") }
        let center = CGPoint(x: f.midX, y: f.midY)
        var d = Displays.containing(center) ?? Displays.main
        if appFrame, let r = ScreenCapturer.appRegion(pid: app(name).processIdentifier, in: d) { d = r }
        let m = Displays.mapping(for: d)
        guard let s = m.toShot(center.x, center.y) else { fail("element is off screen") }
        return (s.x, s.y, m)
    }

    /// Element bounds in frame pixels: x y w h (for click-accuracy benches).
    /// appFrame: in the cropped target-app frame, like `locate --in-app-frame`.
    static func locateRect(app name: String, id: String, appFrame: Bool = false) -> (x: Int, y: Int, w: Int, h: Int) {
        let n = node(app: name, id: id)
        guard let f = n.frame else { fail("element '\(id)' has no frame") }
        var d = Displays.containing(CGPoint(x: f.midX, y: f.midY)) ?? Displays.main
        if appFrame, let r = ScreenCapturer.appRegion(pid: app(name).processIdentifier, in: d) { d = r }
        let m = Displays.mapping(for: d)
        guard let a = m.toShot(f.minX, f.minY), let b = m.toShot(f.maxX, f.maxY) else { fail("element is off screen") }
        return (a.x, a.y, b.x - a.x, b.y - a.y)
    }

    static func read(app name: String, id: String) -> String {
        let n = node(app: name, id: id)
        return n.value ?? n.title
    }

    /// Run command lines locally (no brain). Coordinates are frame pixels of
    /// the main display (or the display holding --app's first window).
    static func act(lines: [String], mode: InputMode, app name: String?, preferAX: Bool = true) {
        let exec = Executor(mode: mode, targetApp: name)
        exec.preferAX = preferAX
        var display = Displays.main
        if let name, let a = Apps.find(name), let w = AXNode.application(pid: a.processIdentifier).windows.first?.frame {
            display = Displays.containing(CGPoint(x: w.midX, y: w.midY)) ?? display
        }
        let mapping = Displays.mapping(for: display)
        let pointerBefore = Displays.pointer
        let frontBefore = Apps.frontmost?.localizedName ?? "?"
        print("mode=\(mode.rawValue) target=\(name ?? "app under point") frame=\(mapping.shotW)x\(mapping.shotH) display=\(display.id)")
        print("before: frontmost=\(frontBefore) pointer=\(fmt(pointerBefore))")
        var parser = LineParser(width: mapping.shotW, height: mapping.shotH)
        var parsed: [ParsedLine] = []
        for l in lines { parsed += parser.feed(l + "\n") }
        for p in parsed {
            guard let cmd = p.command else {
                if case .rejected(let why) = p.result { print("  REJECT \(p.raw): \(why)") }
                continue
            }
            let out = exec.execute(cmd, mapping: mapping)
            let obs = out.observed.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: " ")
            print("  \(out.ok ? "ok  " : "FAIL") \(p.raw)  via=\(out.via)\(out.error.map { " error=\($0)" } ?? "")  \(obs)")
            if mode == .dryRun { for e in out.planned { print("        \(e.describe)") } }
            usleep(120_000)
        }
        exec.releaseAll()
        let pointerAfter = Displays.pointer
        let warped = exec.postedCount > 0 && pointerAfter != pointerBefore
        print("after:  frontmost=\(Apps.frontmost?.localizedName ?? "?") pointer=\(fmt(pointerAfter)) "
            + "pointer_delta=\(String(format: "%.1f", hypot(pointerAfter.x - pointerBefore.x, pointerAfter.y - pointerBefore.y)))pt "
            + "events_posted=\(exec.postedCount)\(warped ? " (pointer changed while events were posted; check for user motion)" : "")")
    }

    /// The element table the client sends for the app (cropped app frame,
    /// like `openskydive-client connect --target-app`), then element lines run against it
    /// (`press #2`, `type #1 "Jev"`) with the same re-check as a session.
    static func elements(app name: String, lines: [String], mode: InputMode) {
        let a = app(name)
        var d = Displays.main
        if let w = AXNode.application(pid: a.processIdentifier).allWindows.first?.frame {
            d = Displays.containing(CGPoint(x: w.midX, y: w.midY)) ?? d
        }
        if let r = ScreenCapturer.appRegion(pid: a.processIdentifier, in: d) { d = r }
        let m = Displays.mapping(for: d)
        let t0 = Date()
        var (entries, truncated) = ElementReader.table(of: a, mapping: m)
        let first = Date().timeIntervalSince(t0) * 1000
        let t1 = Date()
        (entries, truncated) = ElementReader.table(of: a, mapping: m)
        let warm = Date().timeIntervalSince(t1) * 1000
        print(String(format: "frame %dx%d, %d elements%@, read %.0f ms (warm %.0f ms)", m.shotW, m.shotH, entries.count,
                     truncated ? " (truncated)" : "", first, warm))
        for e in entries {
            let i = e.info
            let name = [i.title, i.label, i.placeholder, i.id].compactMap { $0 }.first ?? ""
            let value = i.value.map { " = \"\($0.prefix(40))\"" } ?? ""
            print("#\(i.n ?? 0) \(i.role) \"\(name)\"\(value)\(i.enabled == false ? " (disabled)" : "") @\(i.x + i.w / 2),\(i.y + i.h / 2)")
        }
        guard !lines.isEmpty else { return }
        let exec = Executor(mode: mode, targetApp: name)
        let byN = Dictionary(entries.map { ($0.info.n ?? 0, $0) }, uniquingKeysWith: { a, _ in a })
        for l in lines {
            guard let cmd = CommandParser.parse(l)?.command, let n = cmd.element else { print("  REJECT \(l): not an element line"); continue }
            guard let e = byN[n] else { print("  FAIL \(l): no element #\(n)"); continue }
            let t = Date()
            let out = exec.executeElement(cmd, node: e.ref, expected: e.snapshot, mapping: m)
            let obs = out.observed.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: " ")
            print(String(format: "  %@ %@  via=%@%@  %.0f ms  %@", out.ok ? "ok  " : "FAIL", l, out.via,
                         out.error.map { " error=\($0)" } ?? "", Date().timeIntervalSince(t) * 1000, obs))
            usleep(150_000)
        }
        exec.releaseAll()
    }

    static func fmt(_ p: CGPoint) -> String { String(format: "%.1f,%.1f", p.x, p.y) }
}

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write(Data(("openskydive-client: " + msg + "\n").utf8))
    exit(1)
}
