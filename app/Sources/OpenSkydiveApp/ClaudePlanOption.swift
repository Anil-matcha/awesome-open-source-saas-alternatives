import Foundation
import OpenSkydiveClient
import OpenSkydiveCore
import SwiftUI

/// "Use my Claude plan" for Settings and onboarding. Off by default: it is on
/// only while the provider is Claude plan, which the user picks.
extension AppState {
    var useClaudePlan: Bool { provider == ClaudePlan.providerName }

    func setUseClaudePlan(_ on: Bool) {
        guard on != useClaudePlan else { return }
        if on {
            defaults.set(provider, forKey: "providerBeforeClaude")
            defaults.set(model, forKey: "modelBeforeClaude")
            provider = ClaudePlan.providerName
            model = BrainLaunch.provider(named: provider).defaultModel
        } else {
            let before = defaults.string(forKey: "providerBeforeClaude")
            provider = ModelChoice.providerAfterChatGPTOff(previous: before)
            model = (provider == before ? defaults.string(forKey: "modelBeforeClaude") : nil)
                ?? BrainLaunch.provider(named: provider).defaultModel
        }
        brainSettingsChanged()
    }

    /// Look for the Claude Code CLI and ask it whether it is signed in. Runs only
    /// `claude auth status`; its output becomes a category and is dropped.
    func checkClaudePlan() {
        let env = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let nvm = (try? FileManager.default.contentsOfDirectory(atPath: home + "/.nvm/versions/node"))?
                .map { "\(home)/.nvm/versions/node/\($0)/bin" } ?? []
            let result: ClaudePlan.SignIn
            if let claude = ClaudePlan.find(path: env["PATH"], home: home, explicit: env["OPENSKYDIVE_CLAUDE_BIN"],
                                            nvmBins: nvm, isTrusted: { ChatGPTPlan.trustedExecutable($0) }) {
                result = Self.claudeAuthStatus(claude, env: ChatGPTPlan.childEnvironment(env, codex: claude, home: home,
                                                                                         nvmBins: nvm), home: home)
            } else {
                result = .missing
            }
            DispatchQueue.main.async { self?.claudeSignIn = result }
        }
    }

    private static func claudeAuthStatus(_ claude: String, env: [String: String], home: String) -> ClaudePlan.SignIn {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: claude)
        p.arguments = ["auth", "status"]
        p.environment = env  // trimmed: no keys, trusted PATH folders only
        p.currentDirectoryURL = URL(fileURLWithPath: home)
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        p.standardInput = FileHandle.nullDevice
        do { try p.run() } catch { return .unknown }
        let deadline = Date().addingTimeInterval(10)
        while p.isRunning && Date() < deadline { Thread.sleep(forTimeInterval: 0.05) }
        if p.isRunning { p.terminate(); return .unknown }
        let text = String(decoding: out.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        return ClaudePlan.classify(exitCode: p.terminationStatus, output: text)
    }
}

/// The option row: toggle, one-line explanation, detected state.
struct ClaudePlanRow: View {
    @ObservedObject var state: AppState

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: Binding(get: { state.useClaudePlan }, set: { state.setUseClaudePlan($0) })) {
                Text("Use my Claude plan")
            }
            .disabled(!state.useClaudePlan && !state.claudeSignIn.usable)
            .accessibilityHint(ClaudePlan.explainer)
            Text(ClaudePlan.explainer).font(T.callout).foregroundStyle(P.ink2)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 6) {
                Image(systemName: state.claudeSignIn.usable ? "checkmark.circle.fill" : "info.circle")
                    .foregroundStyle(state.claudeSignIn.usable ? P.landed : P.ink3).font(.system(size: 11))
                Text(state.claudeSignIn.summary).font(T.caption).foregroundStyle(P.ink3)
                Button("Check again") { state.checkClaudePlan() }.buttonStyle(LinkButton())
            }
        }
        .onAppear { if state.claudeSignIn == .unchecked { state.checkClaudePlan() } }
    }
}
