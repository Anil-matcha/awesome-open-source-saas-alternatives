import Foundation
import Testing
@testable import OpenSkydiveClient
@testable import OpenSkydiveCore

/// First run with a real provider, the way the app does it: the key sits in a
/// throwaway Keychain item, the app-owned brain is started with no key in its
/// inherited environment, so the Keychain is the only way in. A dry-run task
/// goes through the reference client with a synthetic frame (no screen
/// capture, nothing posted). Opt in, with OPENROUTER_API_KEY in the environment
/// of the test run only (the test copies it into the throwaway Keychain item):
///
///   OPENSKYDIVE_E2E_KEYS=1 app/scripts/test.sh --filter KeysEndToEndTests
///
/// One small request to openrouter:google/gemini-3.1-flash-lite (well under a cent).
@Suite(.serialized) struct KeysEndToEndTests {
    static let env = ProcessInfo.processInfo.environment
    static var enabled: Bool {
        env["OPENSKYDIVE_E2E_KEYS"] == "1" && !(env["OPENROUTER_API_KEY"] ?? "").isEmpty && BrainProcessTests.hasVenv
    }
    static let root = BrainProcessTests.root
    static let python = BrainProcessTests.venvPython

    func scratch(_ name: String) -> URL {
        let dir = URL(fileURLWithPath: Self.root).appendingPathComponent(".scratch/e2e-keys")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent(name)
    }

    /// A small window with a search field and a Search button.
    func fixtureJPEG() throws -> URL {
        let out = scratch("fixture.jpg")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: Self.python)
        p.arguments = ["-c", """
            import sys
            from PIL import Image, ImageDraw
            im = Image.new("RGB", (800, 500), (236, 236, 236))
            d = ImageDraw.Draw(im)
            d.rectangle([0, 0, 800, 28], fill=(210, 210, 210)); d.text((360, 8), "FixtureApp", fill=(0, 0, 0))
            d.rectangle([60, 120, 520, 156], outline=(120, 120, 120), fill=(255, 255, 255)); d.text((72, 132), "Search", fill=(150, 150, 150))
            d.rectangle([540, 120, 660, 156], fill=(40, 110, 230)); d.text((578, 132), "Search", fill=(255, 255, 255))
            im.save(sys.argv[1], quality=85)
            """, out.path]
        try p.run()
        p.waitUntilExit()
        try #require(p.terminationStatus == 0)
        return out
    }

    /// Run the reference client until the task finishes; return its output.
    func dryRun(port: Int, text: String, jpeg: URL, timeout: TimeInterval = 60) throws -> String {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: Self.python)
        p.arguments = [Self.root + "/scripts/ref_client.py", "--port", String(port), "--jpeg", jpeg.path, "--text", text]
        p.environment = Self.env.filter { !$0.key.hasSuffix("_API_KEY") }
        let outURL = scratch("client-\(port)-\(UUID().uuidString).log")
        FileManager.default.createFile(atPath: outURL.path, contents: nil)
        let h = try FileHandle(forWritingTo: outURL)
        p.standardOutput = h
        p.standardError = h
        try p.run()
        let deadline = Date().addingTimeInterval(timeout)
        var out = ""
        while Date() < deadline, p.isRunning {
            Thread.sleep(forTimeInterval: 0.25)
            out = (try? String(contentsOf: outURL, encoding: .utf8)) ?? ""
            if out.contains("'state': 'done'") || out.contains("'state': 'stopped'") { break }
        }
        if p.isRunning { p.terminate() }
        p.waitUntilExit()
        try? h.close()
        return (try? String(contentsOf: outURL, encoding: .utf8)) ?? out
    }

    @Test(.enabled(if: KeysEndToEndTests.enabled)) func demoThenRealProviderThroughTheKeychain() throws {
        let key = try #require(Self.env["OPENROUTER_API_KEY"])
        let saved = KeychainStore.service
        KeychainStore.service = "ai.openskydive.test.\(UUID().uuidString)"
        defer {
            KeychainStore.delete(account: "OPENROUTER_API_KEY")
            KeychainStore.service = saved
        }
        let b = BrainProcess()
        b.install = BrainLaunch.Install(python: Self.python, root: Self.root)
        b.logURL = scratch("brain.log")
        b.baseEnvironment = Self.env.filter { !$0.key.hasSuffix("_API_KEY") }  // Keychain is the only way in
        defer { b.stop() }
        let port = BrainProcessTests().freePort()
        let jpeg = try fixtureJPEG()
        let live = LiveProviders.appDefault

        // 1. Keyless demo, as a new user's first dry run.
        let demo = BrainProcessTests().ensure(b, port: port, spec: BrainLaunch.spec(provider: "Demo", model: ""),
                                              keys: { KeychainStore.keys(for: BrainLaunch.brainKeyAccounts(provider: "Demo", liveProvider: live)) })
        #expect(demo == .started, "log: \(b.logTail())")
        let demoOut = try dryRun(port: port, text: "show me a dry run", jpeg: jpeg)
        #expect(demoOut.contains("'state': 'done'"), "demo client: \(demoOut.suffix(1500))")

        // 2. The user pastes a key (Onboarding/Settings: KeychainStore.save, then brainSettingsChanged).
        #expect(KeychainStore.save(key, account: "OPENROUTER_API_KEY"))
        let spec = BrainLaunch.spec(provider: "OpenRouter", model: "")
        let real = BrainProcessTests().ensure(b, port: port, spec: spec,
                                              keys: { KeychainStore.keys(for: BrainLaunch.brainKeyAccounts(provider: "OpenRouter", liveProvider: live)) })
        #expect(real == .started && b.spec == spec, "log: \(b.logTail())")
        #expect(b.logTail().contains("uses OPENROUTER_API_KEY, from OpenSkydive.app (Keychain)"), "log: \(b.logTail())")
        let realOut = try dryRun(port: port, text: "Find the blue Search button and say what it does. Dry run: change nothing.", jpeg: jpeg)
        #expect(realOut.contains("'state': 'done'"), "real client: \(realOut.suffix(2000))")
        #expect(realOut.contains("say ") || realOut.contains("computer.commands"), "the model answered: \(realOut.suffix(2000))")
        #expect(!realOut.contains("HTTP 401") && !realOut.contains("needs OPENROUTER_API_KEY"))

        // 3. The key never shows up in what the brain or the client wrote.
        let log = b.logTail(bytes: 200_000)
        #expect(!log.contains(key) && !realOut.contains(key) && !demoOut.contains(key))
        print(BrainLaunch.redact("E2E brain log (key names only):\n" + log.split(separator: "\n").filter { $0.contains("note:") || $0.contains("listening") }.joined(separator: "\n"), secrets: [key]))
        print(BrainLaunch.redact("E2E client tail:\n" + String(realOut.suffix(1200)), secrets: [key]))
    }
}
