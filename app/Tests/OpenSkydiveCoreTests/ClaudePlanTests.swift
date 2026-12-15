import Testing
@testable import OpenSkydiveCore

struct ClaudePlanTests {
    @Test func claudeAccountIsUsable() {
        let json = #"{"loggedIn": true, "authMethod": "claude.ai", "apiProvider": "firstParty"}"#
        #expect(ClaudePlan.classify(exitCode: 0, output: json) == .claudeAccount)
        #expect(ClaudePlan.classify(exitCode: 0, output: json).usable)
    }

    @Test func apiKeyLoginIsNotAPlan() {
        let json = #"{"loggedIn": true, "authMethod": "api_key"}"#
        #expect(ClaudePlan.classify(exitCode: 0, output: json) == .apiKey)
        #expect(!ClaudePlan.classify(exitCode: 0, output: json).usable)
    }

    @Test func signedOutAndGarbage() {
        #expect(ClaudePlan.classify(exitCode: 1, output: #"{"loggedIn": false}"#) == .signedOut)
        #expect(ClaudePlan.classify(exitCode: 1, output: "Not logged in") == .signedOut)
        #expect(ClaudePlan.classify(exitCode: 0, output: "???") == .unknown)
    }

    @Test func findsOnlyTrustedClaude() {
        let hit = ClaudePlan.find(path: "/usr/bin", home: "/fake-home", cwd: "/tmp",
                                  isTrusted: { $0 == "/opt/homebrew/bin/claude" })
        #expect(hit == "/opt/homebrew/bin/claude")
        #expect(ClaudePlan.find(path: "/usr/bin", home: "/fake-home", cwd: "/tmp", isTrusted: { _ in false }) == nil)
        #expect(ClaudePlan.find(path: nil, home: "/fake-home", explicit: "relative/claude", cwd: "/tmp",
                                isTrusted: { _ in true }) == nil)
    }

    @Test func providerIsListedWithoutAKey() {
        let p = BrainLaunch.provider(named: ClaudePlan.providerName)
        #expect(p.vendor == "claudecode" && p.keyAccount == nil)
    }

    @Test func offerPrefersASignedInClaudePlan() {
        let o = ModelChoice.offer(provider: "OpenAI", chatgpt: .missing, claude: .claudeAccount, keySaved: { _ in false })
        #expect(o?.provider == ClaudePlan.providerName)
    }
}
