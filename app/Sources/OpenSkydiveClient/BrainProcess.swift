import Darwin
import Foundation
import OpenSkydiveCore

/// Starts the local brain when nothing listens on the brain port, and stops it
/// when the app quits. Keys come in as environment variables for the child
/// only (never arguments, files, logs or the WebSocket), and are read from the
/// Keychain only when this class starts or checks its own brain: a brain
/// someone else runs never gets them. Output goes to
/// ~/Library/Logs/OpenSkydive/brain.log. The child exits when the app goes away
/// (its stdin closes), so a crash never leaves a brain with stale keys behind.
public final class BrainProcess {
    public enum Outcome: Equatable {
        case alreadyRunning  // someone else's brain answered; we use it as is
        case started
        case failed(String)  // plain words for the UI
    }

    public private(set) var process: Process?
    public private(set) var spec: String?
    public private(set) var args: [String] = []
    /// The command of the brain this object started last (nil before the first start).
    public private(set) var lastCommand: BrainLaunch.Command?
    private(set) var keysPrint: Int?
    private var stdinPipe: Pipe?
    public var startTimeout: TimeInterval = 25
    /// Overrides for tests; the app uses the defaults.
    public var install: BrainLaunch.Install? = BrainProcess.readInstall()
    public var bundlePath = Bundle.main.bundlePath
    public var logURL = BrainProcess.defaultLogURL
    public var baseEnvironment = ProcessInfo.processInfo.environment
    let queue = DispatchQueue(label: "ai.openskydive.brain")

    public static var defaultLogURL: URL {
        let dir = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Logs/OpenSkydive")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("brain.log")
    }

    /// ~/Library/Application Support/OpenSkydive/brain.json, written by `make app`.
    public static var installURL: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("OpenSkydive/brain.json")
    }

    public static func readInstall() -> BrainLaunch.Install? {
        guard let d = try? Data(contentsOf: installURL) else { return nil }
        return try? JSONDecoder().decode(BrainLaunch.Install.self, from: d)
    }

    public static var uvCandidates: [String] {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return [home + "/.local/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv", home + "/.cargo/bin/uv"]
    }

    public init() {}

    public var running: Bool { process?.isRunning == true }

    /// True when something accepts TCP connections on host:port.
    public static func listening(host: String, port: Int) -> Bool {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(UInt16(port).bigEndian)
        addr.sin_addr.s_addr = inet_addr(host == "::1" ? "127.0.0.1" : host)
        let r = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
        }
        return r == 0
    }

    /// Make sure a brain answers at `brainURL`. Starts one with `providerSpec`
    /// when the URL is local and nothing listens; restarts our own child when
    /// the spec or a key changed. `keys` (the Keychain read) is called only for
    /// a brain this object starts or already owns. Calls `done` on the main queue.
    /// `arguments`: extra `serve` flags (voice settings); a change restarts our child too.
    public func ensure(brainURL: String, providerSpec: String, arguments: [String] = [],
                       keys: @escaping () -> [String: String], done: @escaping (Outcome) -> Void) {
        guard let ep = BrainLaunch.localEndpoint(brainURL) else {
            DispatchQueue.main.async { done(.alreadyRunning) }  // remote brain: not ours to start
            return
        }
        queue.async { [self] in
            var current: [String: String]?
            if running {
                let k = keys()
                current = k
                if spec != providerSpec || args != arguments || keysPrint != BrainLaunch.fingerprint(k) { stopNow() }
            }
            if Self.listening(host: ep.host, port: ep.port) {
                let mine = running
                DispatchQueue.main.async { done(mine ? .started : .alreadyRunning) }
                return
            }
            let outcome = start(host: ep.host, port: ep.port, providerSpec: providerSpec, arguments: arguments,
                                keys: current ?? keys())
            DispatchQueue.main.async { done(outcome) }
        }
    }

    func start(host: String, port: Int, providerSpec: String, arguments: [String] = [],
               keys: [String: String]) -> Outcome {
        let cmd: BrainLaunch.Command
        do {
            cmd = try BrainLaunch.command(
                install: install ?? Self.readInstall(), bundlePath: bundlePath, uvCandidates: Self.uvCandidates,
                host: host, port: port, providerSpec: providerSpec, extraArguments: arguments,
                exists: { FileManager.default.fileExists(atPath: $0) })
        } catch {
            return .failed(BrainLaunch.notInstalledMessage)
        }
        lastCommand = cmd
        let p = Process()
        p.executableURL = URL(fileURLWithPath: cmd.executable)
        p.arguments = cmd.arguments
        p.environment = BrainLaunch.childEnvironment(base: baseEnvironment, keys: keys)
        let log = logURL
        // Owner-only log (0600): it never holds keys, but it holds what the brain said.
        FileManager.default.createFile(atPath: log.path, contents: nil, attributes: [.posixPermissions: 0o600])
        if let h = try? FileHandle(forWritingTo: log) {
            p.standardOutput = h
            p.standardError = h
        }
        let pipe = Pipe()  // we keep the write end; it closes when this app exits
        p.standardInput = pipe
        do {
            try p.run()
        } catch {
            return .failed("Could not start the brain (\(cmd.executable)): \(error.localizedDescription)")
        }
        process = p
        spec = providerSpec
        args = arguments
        keysPrint = BrainLaunch.fingerprint(keys)
        stdinPipe = pipe
        let deadline = Date().addingTimeInterval(startTimeout)
        while Date() < deadline {
            if Self.listening(host: host, port: port) { return .started }
            if !p.isRunning { break }
            Thread.sleep(forTimeInterval: 0.2)
        }
        let tail = BrainLaunch.redact(logTail(), secrets: Array(keys.values))
        stopNow()
        return .failed(BrainLaunch.explain(logTail: tail, port: port, bundled: cmd.bundled))
    }

    /// The app went away without quitting cleanly (tests only): close the
    /// brain's stdin as a crash would, and forget the child.
    func simulateAppExit() {
        try? stdinPipe?.fileHandleForWriting.close()
        stdinPipe = nil
    }

    func logTail(bytes: Int = 4000) -> String {
        guard let d = try? Data(contentsOf: logURL) else { return "" }
        return String(decoding: d.suffix(bytes), as: UTF8.self)
    }

    func stopNow() {
        guard let p = process else { return }
        if p.isRunning {
            p.terminate()
            let deadline = Date().addingTimeInterval(3)
            while p.isRunning, Date() < deadline { Thread.sleep(forTimeInterval: 0.05) }
            if p.isRunning { kill(p.processIdentifier, SIGKILL) }
        }
        try? stdinPipe?.fileHandleForWriting.close()
        stdinPipe = nil
        process = nil
        spec = nil
        args = []
        keysPrint = nil
    }

    /// Stop the brain we started (no-op for a brain someone else runs).
    public func stop() { queue.sync { stopNow() } }
}
