import Foundation
import Testing
@testable import OpenSkydiveCore

@Suite struct ChatGPTPlanTests {
    @Test func providerIsKeyFreeNotScriptedAndNotTheDefault() {
        let p = BrainLaunch.provider(named: ChatGPTPlan.providerName)
        #expect(p.vendor == "chatgpt" && p.keyAccount == nil && !p.scripted)
        #expect(BrainLaunch.spec(provider: p.name, model: "") == "chatgpt:default")
        #expect(BrainLaunch.providers[0].name != ChatGPTPlan.providerName)  // off unless picked
        #expect(!BrainLaunch.keyAccounts.contains { $0.contains("CODEX") || $0.contains("CHATGPT") })
        // No Codex credential goes to the brain: only the usual accounts.
        #expect(BrainLaunch.brainKeyAccounts(provider: p.name, liveProvider: "gemini-live:x") ==
                ["GEMINI_API_KEY", "OPENAI_API_KEY"])
        // A real planner: real modes stay available (the gate still checks every line).
        #expect(BrainLaunch.effectiveMode(requested: .background, provider: p.name, driveConsent: false) == .background)
    }

    @Test func findsCodexInUsualFoldersThenAbsolutePathOnly() {
        let home = "/h"
        let present: Set<String> = ["/h/.local/bin/codex"]
        #expect(ChatGPTPlan.find(path: "/usr/bin:/bin", home: home, cwd: "/w", isTrusted: present.contains) == "/h/.local/bin/codex")
        #expect(ChatGPTPlan.find(path: "/opt/x", home: home, cwd: "/w", isTrusted: { $0 == "/opt/x/codex" }) == "/opt/x/codex")
        #expect(ChatGPTPlan.find(path: nil, home: home, cwd: "/w", isTrusted: { _ in false }) == nil)
        let nvm = ["/h/.nvm/versions/node/v20.0.0/bin", "/h/.nvm/versions/node/v24.1.0/bin"]
        #expect(ChatGPTPlan.find(path: "", home: home, nvmBins: nvm, cwd: "/w", isTrusted: { $0.hasPrefix("/h/.nvm") }) ==
                "/h/.nvm/versions/node/v24.1.0/bin/codex")
        // An earlier PATH folder does not shadow a usual install.
        #expect(ChatGPTPlan.find(path: "/early", home: home, cwd: "/w",
                                 isTrusted: { $0 == "/early/codex" || $0 == "/h/.local/bin/codex" }) == "/h/.local/bin/codex")
        // An explicit path is the only one tried.
        #expect(ChatGPTPlan.find(path: "/opt/x", home: home, explicit: "/custom/codex", cwd: "/w",
                                 isTrusted: { $0 == "/opt/x/codex" }) == nil)
    }

    @Test func relativeEmptyAndCurrentFolderPathEntriesNeverRun() {
        var asked: [String] = []
        let yes: (String) -> Bool = { asked.append($0); return !$0.hasPrefix("/h/") }
        for path in [".", "", ":", "./", "bin", "::bin:.", "/w", "/w/", "/w/."] {
            asked = []
            #expect(ChatGPTPlan.find(path: path, home: "/h", cwd: "/w", isTrusted: { p in yes(p) && false }) == nil)
            #expect(asked.allSatisfy { $0.hasPrefix("/") && !$0.hasPrefix("/w/") }, "\(path): \(asked)")
        }
        #expect(ChatGPTPlan.pathDirectories(".:/usr/bin::bin:/w:/opt/x", cwd: "/w") == ["/usr/bin", "/opt/x"])
        #expect(ChatGPTPlan.find(path: nil, home: "/h", explicit: "codex", cwd: "/w", isTrusted: { _ in true }) == nil)
        #expect(ChatGPTPlan.find(path: nil, home: "/h", explicit: "./codex", cwd: "/w", isTrusted: { _ in true }) == nil)
    }

    @Test func ownershipRule() {
        let me: UInt32 = 501
        #expect(ChatGPTPlan.safeOwner(uid: me, gid: 20, mode: 0o755, me: me))
        #expect(ChatGPTPlan.safeOwner(uid: 0, gid: 0, mode: 0o755, me: me))
        #expect(ChatGPTPlan.safeOwner(uid: me, gid: 80, mode: 0o775, me: me))  // Homebrew: admin-writable
        #expect(!ChatGPTPlan.safeOwner(uid: me, gid: 20, mode: 0o775, me: me))  // staff-writable
        #expect(!ChatGPTPlan.safeOwner(uid: me, gid: 20, mode: 0o757, me: me))  // world-writable
        #expect(!ChatGPTPlan.safeOwner(uid: 502, gid: 20, mode: 0o755, me: me))  // someone else's
    }

    @Test func trustedExecutableOnDisk() throws {
        let fm = FileManager.default
        let dir = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("ffcodex-\(UUID().uuidString)")
        try fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o755])
        defer { try? fm.removeItem(at: dir) }
        let exe = dir.appendingPathComponent("codex").path
        fm.createFile(atPath: exe, contents: Data("#!/bin/sh\n".utf8), attributes: [.posixPermissions: 0o755])
        #expect(ChatGPTPlan.trustedExecutable(exe))
        #expect(!ChatGPTPlan.trustedExecutable("codex"))  // relative
        try fm.setAttributes([.posixPermissions: 0o757], ofItemAtPath: exe)
        #expect(!ChatGPTPlan.trustedExecutable(exe))
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: exe)
        try fm.setAttributes([.posixPermissions: 0o777], ofItemAtPath: dir.path)
        #expect(!ChatGPTPlan.trustedExecutable(exe))
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: dir.path)
        #expect(!ChatGPTPlan.trustedExecutable(dir.path))  // a folder is not an executable
    }

    @Test func loginStatusGetsATrimmedEnvironment() {
        let env = ["HOME": "/h", "USER": "u", "PATH": ".:/evil", "OPENAI_API_KEY": "sk-x", "OPENSKYDIVE_APP_KEYS": "OPENAI_API_KEY",
                   "LC_ALL": "C", "HTTPS_PROXY": "http://p"]
        let out = ChatGPTPlan.childEnvironment(env, codex: "/h/.local/bin/codex", home: "/h", isSafeFolder: { $0 != "/h/.bun/bin" })
        #expect(out["OPENAI_API_KEY"] == nil && out["OPENSKYDIVE_APP_KEYS"] == nil)
        #expect(out["LC_ALL"] == "C" && out["HTTPS_PROXY"] == "http://p" && out["HOME"] == "/h")
        let path = (out["PATH"] ?? "").split(separator: ":").map(String.init)
        #expect(path.first == "/h/.local/bin" && path.allSatisfy { $0.hasPrefix("/") })
        #expect(!path.contains("/evil") && !path.contains("/h/.bun/bin"))
    }

    @Test func loginStatusBecomesACategory() {
        #expect(ChatGPTPlan.classify(exitCode: 0, output: "Logged in using ChatGPT\n") == .chatgpt)
        #expect(ChatGPTPlan.classify(exitCode: 0, output: "Logged in using an API key - sk-***1") == .apiKey)
        #expect(ChatGPTPlan.classify(exitCode: 1, output: "Not logged in") == .signedOut)
        #expect(ChatGPTPlan.classify(exitCode: 0, output: "") == .unknown)
        #expect(ChatGPTPlan.SignIn.chatgpt.usable && !ChatGPTPlan.SignIn.apiKey.usable && !ChatGPTPlan.SignIn.missing.usable)
        for s in [ChatGPTPlan.SignIn.unchecked, .missing, .chatgpt, .apiKey, .signedOut, .unknown] {
            #expect(!s.summary.isEmpty && !s.summary.contains("sk-"))
        }
        #expect(ChatGPTPlan.explainer.contains("never reads your Codex sign-in"))
    }
}
