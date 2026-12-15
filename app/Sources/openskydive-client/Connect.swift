import AppKit
import AVFoundation
import OpenSkydiveClient
import OpenSkydiveCore

/// `openskydive-client connect`: the full client stack without the menu-bar UI.
enum Connect {
    static var session: ClientSession?
    static var overlay: OverlayController?

    static func run(_ args: Args) {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        var cfg = SessionConfig()
        if let b = args.options["brain"] {
            let s = b.contains("/v1/") ? b : b.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/v1/session"
            guard let u = URL(string: s) else { fail("bad --brain URL") }
            cfg.brainURL = u
        }
        cfg.mode = args.mode(default: .background)
        cfg.driveConsent = args.flags.contains("drive-consent")
        if cfg.mode == .drive && !cfg.driveConsent { fail("drive mode needs --drive-consent (it moves your real pointer)") }
        cfg.targetApp = args.app
        guard let capture = CaptureMode.resolve(args.options["capture"], targetApp: args.app) else {
            fail("unknown capture '\(args.options["capture"] ?? "")' (screen|app)")
        }
        if capture == .app && args.app == nil { fail("--capture app needs --target-app NAME") }
        cfg.captureMode = capture
        if let c = args.options["confirmations"] { cfg.confirmations = (c != "off") }
        cfg.capture.maxFPS = Double(args.options["fps"] ?? "4") ?? 4
        cfg.capture.cropToTarget = !args.flags.contains("full-display")
        cfg.captureEnabled = !args.flags.contains("no-capture")
        if let c = args.options["confirm"] { cfg.autoConfirm = (c == "yes") }
        cfg.flyToTargets = args.flags.contains("overlay")
        if let i = args.options["interrupt-on-input"] { cfg.interruptOnUserInput = (i == "yes") }
        if let t = args.options["pointer-tolerance"] {
            guard let tol = PointerTolerance(rawValue: t) else { fail("--pointer-tolerance takes sensitive, standard or assistive") }
            cfg.pointerTolerance = tol
        }
        cfg.speakLive = args.flags.contains("speak")
        // --tts system|openai|off: speak `say` lines (off by default here).
        switch args.options["tts"] {
        case nil, "off": break
        case "system": cfg.speech = SpeechSettings(engine: .system)
        case "openai":
            cfg.speech = SpeechSettings(engine: .openai)
            cfg.speechKey = { ProcessInfo.processInfo.environment["OPENAI_API_KEY"] }
        case let t?: fail("unknown --tts '\(t)' (system|openai|off)")
        }
        if args.flags.contains("overlay") {
            let o = OverlayController()
            o.show()
            overlay = o
        }
        let s = ClientSession(config: cfg, overlay: overlay)
        let t0 = Date()
        func log(_ m: String) { print(String(format: "[%6.2f] ", Date().timeIntervalSince(t0)) + m); fflush(stdout) }
        var frames = 0
        s.events.log = log
        if cfg.captureEnabled {
            log(capture == .screen
                ? "capture: the whole screen (every window) goes to the brain and its models; --capture app --target-app NAME sends one app only"
                : "capture: Private mode, only \(args.app ?? "?")'s windows")
        }
        s.events.connected = { c in
            log("session.created \(c.session) brain=\(c.brain ?? "?") provider=\(c.provider ?? "?") decider=\(c.decider ?? "?")")
            if let text = args.options["text"] {
                // Give capture a moment so the brain has a frame to plan on.
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { log("input.text.append \"\(text)\""); s.sendText(text) }
            }
            if args.flags.contains("live") || args.options["live-provider"] != nil {
                log("live.start \(args.options["live-provider"] ?? "(brain default)")")
                s.startLive(provider: args.options["live-provider"])
            }
        }
        s.events.liveState = { l in log("live \(l.on ? "on" : "off") \(l.provider ?? "")\(l.fps.map { " fps=\($0)" } ?? "")\(l.error.map { " error=\($0)" } ?? "")") }
        s.events.liveTranscript = { t in if t.final == true { log("\(t.role): \"\(t.text)\"") } }
        s.events.axQuery = { _, n, ms in log(String(format: "ax.query -> %d elements in %.0f ms", n, ms)) }
        s.events.disconnected = { why in log("disconnected: \(why)"); exit(why.contains("1000") ? 0 : 3) }
        s.events.label = { l in log("label \(l.label)\(l.detail.map { " (\($0))" } ?? "")") }
        s.events.say = { log("say \"\($0)\"") }
        s.events.guide = { m in
            func f(_ v: CGFloat) -> String { String(format: "%.1f", Double(v)) }
            var line = "guide \(m.kind)"
            if let p = m.point { line += " at \(f(p.x)),\(f(p.y))" }
            if let r = m.rect { line += " rect \(f(r.minX)),\(f(r.minY)),\(f(r.width)),\(f(r.height))" }
            if let l = m.label { line += " label \"\(l)\"" }
            log(line)
            // With the overlay: where the companion is once the flight lands.
            if m.kind == "point", let o = overlay {
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.6) {
                    let tip = o.model.pose.tip
                    let labels = o.model.ink.filter { $0.shape == "label" }.compactMap(\.text)
                    log("overlay landed at \(f(tip.x)),\(f(tip.y)) labels \(labels)")
                }
            }
        }
        s.events.task = { t in log("task \(t.task_id) \(t.state) \"\(t.title)\"") }
        s.events.error = { e in log("error \(e.code): \(e.message)") }
        s.events.clock = { c in
            log("clock \(c.cmd_id) obs=\(fmt(c.obs)) net=\(fmt(c.net)) inf=\(fmt(c.inf)) disp=\(fmt(c.disp)) app=\(fmt(c.app)) fb=\(fmt(c.fb))")
        }
        s.events.safety = { e, done in if done { log("safety \(e.cmd_id) \(e.outcome ?? "?")\(e.reason.map { ": \($0)" } ?? "")") } }
        s.events.frame = { f in
            frames += 1
            if frames == 1 || frames % 20 == 0 { log("frame seq=\(f.seq) \(f.width)x\(f.height) \(f.jpeg.count / 1024) KB") }
        }
        s.events.commandDone = { c, out in
            let obs = out.observed.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: " ")
            log("cmd \(c.cmd_id) \(out.ok ? "ok" : "FAIL") \(c.line)  via=\(out.via)\(out.error.map { " error=\($0)" } ?? "") \(obs)")
        }
        session = s
        s.start()
        if let once = args.options["once"].flatMap(Double.init) {
            DispatchQueue.main.asyncAfter(deadline: .now() + once) {
                log("done after \(once) s; frames sent \(s.connection.sentFrames), events sent \(s.connection.sentEvents)")
                s.close()
                exit(0)
            }
        }
        app.run()
    }

    static func fmt(_ v: Double?) -> String { v.map { String(format: "%.0f", $0) } ?? "-" }
}

/// `openskydive-client doctor`: permissions, displays, keyboard layout. Prompts for nothing.
enum Doctor {
    static func run() {
        func line(_ k: String, _ ok: Bool, _ note: String = "") { print("\(ok ? "ok  " : "MISS") \(k)\(note.isEmpty ? "" : "  (\(note))")") }
        line("Screen Recording", CGPreflightScreenCaptureAccess())
        line("Accessibility", AXPermission.trusted)
        line("Post events", CGPreflightPostEventAccess())
        line("Listen to input", CGPreflightListenEventAccess(), "needed to stop when you touch the mouse or keyboard")
        let mic = AVCaptureDevice.authorizationStatus(for: .audio)
        line("Microphone", mic == .authorized, mic == .notDetermined ? "not asked yet" : "")
        for d in Displays.all() {
            let m = Displays.mapping(for: d)
            print("     display \(d.id): \(Int(d.widthPt))x\(Int(d.heightPt)) pt @\(d.scale)x origin \(Int(d.x)),\(Int(d.y)) -> frames \(m.shotW)x\(m.shotH)")
        }
        print("     keyboard layout: \(KeyboardLayout.shared.currentLayoutID)  'a' -> key \(KeyboardLayout.shared.keyCode(for: "a").map(String.init) ?? "?")")
    }
}
