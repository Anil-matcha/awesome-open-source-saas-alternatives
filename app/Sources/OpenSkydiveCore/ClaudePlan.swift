import Foundation

/// "Use my Claude plan": the brain plans through the Claude Code CLI the user
/// installed and signed in with (`claude auth login`). Pure logic here, so it
/// is testable: where to look for `claude`, and how to read `claude auth status`.
///
/// OpenSkydive never installs Claude Code and never opens its credential
/// files: it only runs the CLI. The status output is reduced to a category and
/// thrown away. Folder and ownership rules are shared with ChatGPTPlan.
public enum ClaudePlan {
    /// The name in the provider list (BrainLaunch.providers) and in UserDefaults.
    public static let providerName = "Claude plan"

    public static let explainer =
        "Plans with your Claude subscription through the Claude Code CLI you signed in with. No API key; OpenSkydive only runs the CLI and never reads your Claude sign-in."

    public enum SignIn: Equatable, Sendable {
        case unchecked, missing, claudeAccount, apiKey, signedOut, unknown

        public var summary: String {
            switch self {
            case .unchecked: return "Checking for the Claude Code CLI"
            case .missing: return "Claude Code CLI not found. Install it, then run claude auth login in Terminal."
            case .claudeAccount: return "Claude Code CLI found, signed in with your Claude account."
            case .apiKey: return "Claude Code is signed in with an API key, not a Claude plan. Run claude auth login and pick your Claude account."
            case .signedOut: return "Claude Code CLI found but not signed in. Run claude auth login in Terminal."
            case .unknown: return "Claude Code CLI found; could not tell if it is signed in."
            }
        }

        /// The option can be turned on only with a Claude account sign-in.
        public var usable: Bool { self == .claudeAccount }
    }

    /// The absolute path of the first trusted `claude`. An explicit choice
    /// (OPENSKYDIVE_CLAUDE_BIN) must be absolute and trusted, and nothing else is tried.
    public static func find(path: String?, home: String, explicit: String? = nil, nvmBins: [String] = [],
                            cwd: String? = FileManager.default.currentDirectoryPath,
                            isTrusted: (String) -> Bool) -> String? {
        if let explicit, !explicit.trimmingCharacters(in: .whitespaces).isEmpty {
            let p = (explicit as NSString).expandingTildeInPath
            return p.hasPrefix("/") && isTrusted(p) ? p : nil
        }
        var seen = Set<String>()
        for dir in ChatGPTPlan.candidateDirectories(home: home, nvmBins: nvmBins)
            + ChatGPTPlan.pathDirectories(path, cwd: cwd)
        where dir.hasPrefix("/") && seen.insert(dir).inserted {
            let candidate = (dir as NSString).appendingPathComponent("claude")
            if isTrusted(candidate) { return candidate }
        }
        return nil
    }

    /// `claude auth status` (JSON) -> a category. The text itself is never kept.
    public static func classify(exitCode: Int32, output: String) -> SignIn {
        if let data = output.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let loggedIn = obj["loggedIn"] as? Bool {
            guard loggedIn else { return .signedOut }
            let method = (obj["authMethod"] as? String ?? "").lowercased()
            if method.contains("api") || method.contains("key") { return .apiKey }
            return method.isEmpty ? .unknown : .claudeAccount
        }
        let t = output.lowercased()
        if exitCode != 0 || t.contains("not logged in") { return .signedOut }
        return .unknown
    }
}
