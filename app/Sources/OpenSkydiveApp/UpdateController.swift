import AppKit
import OpenSkydiveClient
import OpenSkydiveCore

/// "Check for Updates..." and the opt-in daily check (design: src/openskydive/update.py).
///
/// Flow: check (one GET, in the brain), then "OpenSkydive X is available (you
/// have Y). Download?", download with progress in the menu (the brain checks
/// the signed manifest and SHA-256), stage and check the code signature, then
/// "Ready. Restart and install?". Two confirmations; never during a task.
/// Nothing runs until the user clicks or turns the daily check on.
final class UpdateController: NSObject {
    enum Phase: Equatable {
        case idle
        case checking
        case available(UpdateCheck.Offer)
        case downloading(UpdateCheck.Offer, percent: Int)
        case ready(UpdateCheck.Offer, UpdateInstaller.Staged)
        case installing
    }

    let state: AppState
    let installer: UpdateInstaller
    let appURL: URL
    let current: String
    private(set) var phase: Phase = .idle { didSet { DispatchQueue.main.async { self.changed() } } }
    /// The menu item to keep current (title and action), set by the app delegate.
    var changed: () -> Void = {}
    private var timer: Timer?
    private let work = DispatchQueue(label: "ai.openskydive.update")

    /// The app's own folder; a dev or test run sets OPENSKYDIVE_UPDATE_PROFILE
    /// so it never touches the real one.
    static var profile: URL {
        if let p = ProcessInfo.processInfo.environment["OPENSKYDIVE_UPDATE_PROFILE"], p.hasPrefix("/") {
            return URL(fileURLWithPath: p)
        }
        return FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("OpenSkydive")
    }

    init(state: AppState, appURL: URL = Bundle.main.bundleURL,
         current: String = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0.0.0") {
        self.state = state
        self.appURL = appURL
        self.current = current
        installer = UpdateInstaller(profile: Self.profile)
        super.init()
    }

    /// On launch: count the launch of a just-installed build, watch its brain,
    /// and start the daily timer (which does nothing while the setting is off).
    func start() {
        installer.recordLaunch(version: current)
        state.brainHealth = { [weak self] ok in self?.brainResult(ok: ok) }
        timer = Timer.scheduledTimer(withTimeInterval: 3600, repeats: true) { [weak self] _ in self?.dailyTick() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in self?.dailyTick() }
    }

    var lastCheck: Date? { state.defaults.object(forKey: "updateLastCheck") as? Date }

    func dailyTick() {
        guard phase == .idle,
              UpdateCheck.shouldCheck(.daily, dailyOptIn: state.updateDaily, lastCheck: lastCheck) else { return }
        check(.daily)
    }

    var taskRunning: Bool {
        state.current != nil || ![.idle, .done, .error].contains(state.label)
    }

    func runner() -> UpdateCheck.Runner? {
        guard let cmd = try? BrainLaunch.pythonCommand(
            UpdateCheck.module, install: BrainProcess.readInstall(), bundlePath: appURL.path,
            uvCandidates: BrainProcess.uvCandidates, exists: { FileManager.default.fileExists(atPath: $0) })
        else { return nil }
        return UpdateCheck.Runner(command: cmd)
    }

    // MARK: - Menu

    var menuTitle: String {
        switch phase {
        case .idle: return "Check for Updates…"
        case .checking: return "Checking for Updates…"
        case .available(let o): return "Download OpenSkydive \(o.version)…"
        case .downloading(let o, let pct): return "Downloading OpenSkydive \(o.version)… \(pct)%"
        case .ready(let o, _): return "Restart to Install OpenSkydive \(o.version)…"
        case .installing: return "Installing…"
        }
    }

    var menuEnabled: Bool {
        switch phase {
        case .checking, .downloading, .installing: return false
        default: return true
        }
    }

    /// The menu item's action: what the next step is depends on the phase.
    @objc func menuAction() {
        switch phase {
        case .idle: check(.user)
        case .available(let o): askToDownload(o)
        case .ready(let o, let s): askToRestart(o, s)
        default: break
        }
    }

    @objc func rollbackAction() { askToRollback() }

    // MARK: - Steps

    func check(_ trigger: UpdateCheck.Trigger) {
        guard phase == .idle, UpdateCheck.shouldCheck(trigger, dailyOptIn: state.updateDaily, lastCheck: lastCheck) else { return }
        guard let r = runner() else {
            if trigger == .user { fail(BrainLaunch.notInstalledMessage, releases: nil) }
            return
        }
        phase = .checking
        let current = self.current
        work.async { [weak self] in
            let outcome = r.check(current: current)
            DispatchQueue.main.async {
                guard let self else { return }
                self.state.defaults.set(Date(), forKey: "updateLastCheck")
                self.phase = .idle
                self.handle(outcome, trigger: trigger)
            }
        }
    }

    func handle(_ outcome: UpdateCheck.Outcome, trigger: UpdateCheck.Trigger) {
        switch UpdateCheck.next(after: outcome, trigger: trigger) {
        case .askToDownload:
            if case .available(let o) = outcome {
                phase = .available(o)
                askToDownload(o)
            }
        case .notifyOnly:
            if case .available(let o) = outcome {
                phase = .available(o)
                state.updateNote = "OpenSkydive \(o.version) is available (you have \(o.current))."
            }
        case .tellUser(let words):
            switch outcome {
            case .noKey(_, let u): tell(words, releases: u)
            case .failed(_, let u): fail(words, releases: u)
            default: tell(words, releases: nil)
            }
        case .stayQuiet:
            break
        }
    }

    func askToDownload(_ o: UpdateCheck.Offer) {
        state.updateNote = nil
        let a = alert("OpenSkydive \(o.version) is available (you have \(o.current)). Download?",
                      "\(ByteCountFormatter.string(fromByteCount: o.asset.size, countStyle: .file)) from GitHub. "
                      + "OpenSkydive checks its signature before anything is installed.",
                      buttons: ["Download", "Later", "Release notes"])
        switch a {
        case .alertFirstButtonReturn: download(o)
        case .alertThirdButtonReturn: if let u = o.notesURL { NSWorkspace.shared.open(u) }
        default: break  // Later: stays in the menu as "Download OpenSkydive X…"
        }
    }

    func download(_ o: UpdateCheck.Offer) {
        guard let r = runner() else { return fail(BrainLaunch.notInstalledMessage, releases: nil) }
        phase = .downloading(o, percent: 0)
        let dir = installer.updatesDir.path, current = self.current, app = appURL, installer = self.installer
        work.async { [weak self] in
            let outcome = r.download(current: current, to: dir) { done, total in
                let pct = Int(done * 100 / max(total, 1))
                DispatchQueue.main.async {
                    guard let self, case .downloading(let o2, let old) = self.phase, old != pct else { return }
                    self.phase = .downloading(o2, percent: pct)
                }
            }
            guard case .downloaded(let got) = outcome, let path = got.path else {
                DispatchQueue.main.async {
                    self?.phase = .idle
                    if case .failed(let why, let u) = outcome { self?.fail(why, releases: u ?? o.releasesURL) }
                    else { self?.fail(UpdateCheck.unreadable, releases: o.releasesURL) }
                }
                return
            }
            let staged: Result<UpdateInstaller.Staged, Error> = Result {
                try installer.stage(dmg: URL(fileURLWithPath: path), runningApp: app, expectedVersion: got.version,
                                    manifestTeamID: got.asset.teamID)
            }
            try? FileManager.default.removeItem(atPath: path)  // the DMG is not needed once staged
            DispatchQueue.main.async {
                guard let self else { return }
                switch staged {
                case .success(let s):
                    self.phase = .ready(got, s)
                    self.askToRestart(got, s)
                case .failure(let e):
                    self.phase = .idle
                    self.fail((e as? UpdateInstall.Failure)?.message ?? e.localizedDescription, releases: got.releasesURL)
                }
            }
        }
    }

    func askToRestart(_ o: UpdateCheck.Offer, _ s: UpdateInstaller.Staged) {
        var info = "OpenSkydive \(o.version) is downloaded and verified. OpenSkydive quits and opens again."
        if let note = s.note { info += "\n\n" + note }
        let a = alert("Ready. Restart and install?", info, buttons: ["Restart", "Later"], safeDefault: 1)
        guard a == .alertFirstButtonReturn else { return }
        if case .waitForTask(let why) = UpdateCheck.installGate(taskRunning: taskRunning) {
            tell(why, releases: nil)
            return
        }
        install(s)
    }

    func install(_ s: UpdateInstaller.Staged) {
        guard !appURL.path.contains("/AppTranslocation/") else {
            return fail("macOS is running OpenSkydive from a temporary copy. Move OpenSkydive to Applications, open it "
                        + "from there, then check again.", releases: nil)
        }
        phase = .installing
        state.session?.close()
        state.brain.stop()
        do {
            try installer.install(s, runningApp: appURL)
        } catch {
            phase = .idle
            installer.cleanDownloads(runningApp: appURL)
            state.connect()  // nothing changed: bring the session back
            return fail((error as? UpdateInstall.Failure)?.message ?? error.localizedDescription, releases: nil)
        }
        relaunch()
    }

    /// Open the app again once this process has exited, so the new build
    /// never meets this one's brain or shortcuts, then quit.
    func relaunch() {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = ["-c", "while kill -0 \"$1\" 2>/dev/null; do sleep 0.2; done; /usr/bin/open \"$2\"", "sh",
                       String(ProcessInfo.processInfo.processIdentifier), appURL.path]
        try? p.run()
        NSApp.terminate(nil)
    }

    // MARK: - Rollback

    func brainResult(ok: Bool) {
        if case .offerRollback = installer.recordBrain(ok: ok, version: current) {
            changed()
            DispatchQueue.main.async { self.askToRollback() }
        }
    }

    func askToRollback() {
        guard let old = installer.rollbackVersion else { return }
        let a = alert("Go back to OpenSkydive \(old)?",
                      "OpenSkydive \(current)'s brain did not start twice in a row. Going back restores the version you "
                      + "had before the update.", buttons: ["Go back to \(old)", "Keep \(current)"], safeDefault: 1)
        guard a == .alertFirstButtonReturn else { return }
        if case .waitForTask(let why) = UpdateCheck.installGate(taskRunning: taskRunning) { return tell(why, releases: nil) }
        state.session?.close()
        state.brain.stop()
        do {
            try installer.rollback(runningApp: appURL)
        } catch {
            state.connect()
            return fail((error as? UpdateInstall.Failure)?.message ?? error.localizedDescription, releases: nil)
        }
        relaunch()
    }

    // MARK: - Words

    func fail(_ words: String, releases: URL?) {
        if alert("OpenSkydive could not update", words, buttons: releases == nil ? ["OK"] : ["OK", "View releases"])
            == .alertSecondButtonReturn, let releases {
            NSWorkspace.shared.open(releases)
        }
    }

    func tell(_ words: String, releases: URL?) {
        if alert(words, "", buttons: releases == nil ? ["OK"] : ["OK", "View releases"]) == .alertSecondButtonReturn,
           let releases {
            NSWorkspace.shared.open(releases)
        }
    }

    @discardableResult
    /// `safeDefault`: the index of the button that Return presses. The
    /// Restart and Go back dialogs open on their own, so a stray Return must
    /// answer Later / Keep, never the action. Later / Keep also has focus, so Space
    /// presses it too: the action needs a click.
    func alert(_ title: String, _ info: String, buttons: [String], safeDefault: Int? = nil) -> NSApplication.ModalResponse {
        NSApp.activate(ignoringOtherApps: true)
        let a = NSAlert()
        a.messageText = title
        a.informativeText = info
        for b in buttons { a.addButton(withTitle: b) }
        if let i = safeDefault, a.buttons.indices.contains(i) {
            for b in a.buttons { b.keyEquivalent = "" }
            a.buttons[i].keyEquivalent = "\r"
            a.window.initialFirstResponder = a.buttons[i]
        }
        return a.runModal()
    }
}
