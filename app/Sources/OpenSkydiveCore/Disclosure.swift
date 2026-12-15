import Foundation

/// What OpenSkydive tells people about the data it sends, and to whom. Pure, so
/// the wording is tested and the same in onboarding, the popover and the
/// menu bar.
public enum Disclosure {
    /// The company that receives data for a brain vendor prefix; nil when
    /// nothing leaves the Mac (a local model, the scripted Demo).
    public static func company(vendor: String) -> String? {
        switch vendor.lowercased() {
        case "openrouter": return "OpenRouter"
        case "openai", "openai-realtime", "realtime": return "OpenAI"
        case "chatgpt", "codex": return "OpenAI"  // ChatGPT plan: screenshots go to OpenAI through the Codex CLI
        case "anthropic": return "Anthropic"
        case "gemini", "gemini-live", "gemini-computer-use": return "Google"
        case "deepseek": return "DeepSeek"
        case "dashscope", "qwen", "qwen-omni": return "Alibaba Cloud"
        default: return nil
        }
    }

    /// The company behind a routed model id (`google/gemini-3.1-flash-lite`
    /// on OpenRouter -> Google); nil when the prefix is unknown.
    public static func modelCompany(_ model: String) -> String? {
        guard let prefix = model.split(separator: "/").first, model.contains("/") else { return nil }
        switch prefix.lowercased() {
        case "google": return "Google"
        case "openai": return "OpenAI"
        case "anthropic": return "Anthropic"
        case "meta-llama", "meta": return "Meta"
        case "mistralai", "mistral": return "Mistral"
        case "qwen": return "Alibaba Cloud"
        case "x-ai", "xai": return "xAI"
        case "deepseek": return "DeepSeek"
        case "moonshotai": return "Moonshot AI"
        case "z-ai": return "Zhipu AI"
        case "amazon": return "Amazon"
        case "microsoft": return "Microsoft"
        case "cohere": return "Cohere"
        default: return nil
        }
    }

    /// The planner's recipient as people read it: "OpenAI", or for a router
    /// that passes the request on, "OpenRouter (Google model)".
    public static func plannerName(provider: String, model: String?) -> String? {
        guard let company = company(vendor: BrainLaunch.provider(named: provider).vendor) else { return nil }
        guard let model, let routed = modelCompany(model), routed != company else { return company }
        return "\(company) (\(routed) model)"
    }

    /// Who receives data while OpenSkydive runs: the planner's company (with the
    /// model's company when a router forwards it), the Live model's (pass it
    /// only while Live is on), and OpenAI when its key is saved
    /// (push-to-talk speech-to-text and the safety check).
    /// `localBaseURL`: where the Local (Ollama) model runs. Only a loopback
    /// address keeps frames on this Mac; any other host is named.
    /// `voiceLocal`: the connected brain reported that speech-to-text runs on
    /// this Mac (`session.created.voice_local`). It refuses Live, so no voice
    /// goes to the Live model's company and it is not named. OpenAI stays
    /// named with its key saved: the safety check still uses it.
    public static func recipients(provider: String, model: String? = nil, liveProvider: String?, openAIKey: Bool,
                                  localBaseURL: String? = nil, voiceLocal: Bool = false) -> [String] {
        var out: [String] = []
        func add(_ name: String?) { if let name, !out.contains(name) { out.append(name) } }
        add(plannerName(provider: provider, model: model))
        if BrainLaunch.provider(named: provider).vendor == "ollama" { add(localServer(baseURL: localBaseURL)) }
        if !voiceLocal, let live = liveProvider, let vendor = live.split(separator: ":").first {
            add(company(vendor: String(vendor)))
        }
        if openAIKey { add("OpenAI") }
        return out
    }

    /// True for localhost and loopback addresses (127.0.0.0/8, ::1), the same
    /// rule the brain uses; any other name may resolve off this Mac.
    public static func isLoopback(host: String) -> Bool {
        let h = host.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        if h == "localhost" || h == "::1" || h == "0:0:0:0:0:0:0:1" { return true }
        let parts = h.split(separator: ".", omittingEmptySubsequences: false)
        return parts.count == 4 && parts[0] == "127" && parts.allSatisfy { UInt8($0) != nil }
    }

    /// The Local model's server when it is not on this Mac ("the Ollama
    /// server at gpu-box.lan"); nil for the default or a loopback address.
    public static func localServer(baseURL: String?) -> String? {
        guard let raw = baseURL?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        guard let host = URL(string: raw)?.host, !host.isEmpty else { return "the Ollama server at \(raw)" }
        return isLoopback(host: host) ? nil : "the Ollama server at \(host)"
    }

    /// The Ollama base URL the brain the app starts will use: the
    /// OPENSKYDIVE_OLLAMA_BASE_URL variable, else `ollama` under
    /// `[base_urls]` (or `base_urls.ollama`) in the brain's config file.
    public static func ollamaBaseURL(env: [String: String], configText: String?) -> String? {
        if let v = env["OPENSKYDIVE_OLLAMA_BASE_URL"], !v.isEmpty { return v }
        guard let text = configText else { return nil }
        var section = ""
        for raw in text.split(separator: "\n", omittingEmptySubsequences: false) {
            let line = raw.split(separator: "#", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? ""
            let t = line.trimmingCharacters(in: .whitespaces)
            if t.hasPrefix("[") { section = t.trimmingCharacters(in: CharacterSet(charactersIn: "[] ")); continue }
            guard let eq = t.firstIndex(of: "=") else { continue }
            let key = t[..<eq].trimmingCharacters(in: .whitespaces).replacingOccurrences(of: "\"", with: "")
            let value = t[t.index(after: eq)...].trimmingCharacters(in: .whitespaces)
                .trimmingCharacters(in: CharacterSet(charactersIn: "\"'"))
            if (section == "base_urls" && key == "ollama") || (section.isEmpty && key == "base_urls.ollama") { return value }
        }
        return nil
    }

    /// "OpenAI", "OpenAI and Google", "OpenRouter, Google and OpenAI".
    public static func list(_ names: [String]) -> String {
        switch names.count {
        case 0: return ""
        case 1: return names[0]
        default: return names.dropLast().joined(separator: ", ") + " and " + names[names.count - 1]
        }
    }

    /// The first-run screen, shown once before any frame is sent. With
    /// `voiceLocal`, speech becomes text on this Mac and the voice is not sent.
    /// With memory on (the default) it also says what memory sends.
    public static func firstRun(recipients: [String], voiceLocal: Bool = false, memoryOn: Bool = false) -> String {
        guard !recipients.isEmpty else {
            let base = "OpenSkydive reads your screen, your voice and the text of the app you are using on this Mac only, while it is running."
            return memoryOn ? base + " " + memoryLocal : base
        }
        let base = voiceLocal
            ? "OpenSkydive sends your screen and the text of the app you are using to \(list(recipients)), while it is running. Your voice stays on this Mac."
            : "OpenSkydive sends your screen, your voice and the text of the app you are using to \(list(recipients)), while it is running."
        return memoryOn ? base + " " + memorySent : base
    }

    static let voiceStays = "; your voice stays on this Mac"

    /// Memory (Settings > Privacy), when the model is remote.
    public static let memorySent = "Memory is on: your requests also carry a short list of your recent tasks and stated preferences, kept only on this Mac in ~/.openskydive."
    /// Memory with a model on this Mac: nothing leaves it.
    public static let memoryLocal = "Memory is on: your recent tasks and stated preferences stay on this Mac in ~/.openskydive."

    /// The first-run screen for the current setup. The Live model's company
    /// is named only while Live is on: with Live off nothing goes to it, so
    /// the Demo model with Live off and no OpenAI key stays on this Mac.
    /// Turning Live on later asks again with it named (`Consent`).
    public static func firstRun(provider: String, model: String?, liveProvider: String, liveOn: Bool,
                                openAIKey: Bool, localBaseURL: String? = nil, voiceLocal: Bool = false,
                                memoryOn: Bool = false) -> String {
        firstRun(recipients: recipients(provider: provider, model: model, liveProvider: liveOn ? liveProvider : nil,
                                        openAIKey: openAIKey, localBaseURL: localBaseURL, voiceLocal: voiceLocal),
                 voiceLocal: voiceLocal, memoryOn: memoryOn)
    }

    /// What the user agreed to: the set of companies named in the disclosure
    /// they accepted (nil before the first acceptance). Turning Live on or
    /// switching the model can add a company; nothing goes to it until the
    /// user accepts a disclosure that names it.
    public struct Consent: Equatable, Sendable {
        public private(set) var accepted: Set<String>?

        public init(accepted: Set<String>? = nil) { self.accepted = accepted }

        /// Companies in `recipients` not accepted yet (all of them before the
        /// first acceptance), in the order given.
        public func unaccepted(_ recipients: [String]) -> [String] {
            recipients.filter { !(accepted ?? []).contains($0) }
        }

        /// True when the disclosure was accepted once and covers everyone in
        /// `recipients`. An empty list (everything stays on this Mac) still
        /// needs the first acceptance.
        public func covers(_ recipients: [String]) -> Bool {
            accepted != nil && unaccepted(recipients).isEmpty
        }

        /// "I understand": the accepted set grows to include `recipients`.
        public mutating func accept(_ recipients: [String]) {
            accepted = (accepted ?? []).union(recipients)
        }

        /// The stored form (sorted names), nil before the first acceptance.
        public var stored: [String]? { accepted.map { $0.sorted() } }

        /// From UserDefaults. `legacyAccepted` is the old plain flag: an
        /// install that accepted before the set existed agreed to what that
        /// screen named, `legacyRecipients`.
        public static func load(stored: [String]?, legacyAccepted: Bool, legacyRecipients: () -> [String]) -> Consent {
            if let stored { return Consent(accepted: Set(stored)) }
            return legacyAccepted ? Consent(accepted: Set(legacyRecipients())) : Consent()
        }
    }

    /// The extra line when the disclosure is shown again: who is new.
    public static func newRecipientsLine(_ new: [String]) -> String? {
        new.isEmpty ? nil : "New since you last agreed: \(list(new))."
    }

    /// The line under it, next to the Private mode link.
    public static let privateModeHint = "Private mode sends only the windows of one app you pick."

    /// The menu-bar line. While OpenSkydive works on something (a task, push to
    /// talk, Live): "Screen → OpenAI", "Safari → OpenAI, Google". While idle
    /// frames stay with the brain on this Mac until you ask: "Shared with
    /// OpenAI when you ask".
    public static func menuBarTitle(capture: CaptureMode, targetApp: String?, recipients: [String], active: Bool = true) -> String {
        let app = targetApp.flatMap { $0.isEmpty ? nil : $0 }
        if capture == .app && app == nil { return "Private: no app picked" }
        if recipients.isEmpty { return "Stays on this Mac" }
        guard active else { return "Shared with \(list(recipients)) when you ask" }
        return "\(capture == .screen ? "Screen" : app ?? "") → \(recipients.joined(separator: ", "))"
    }

    /// The indicator sentence (tooltip, popover, Settings): what is sent, and
    /// to whom; while idle, that it is shared only when you ask.
    public static func indicator(capture: CaptureMode, targetApp: String?, recipients: [String], active: Bool = true,
                                 voiceLocal: Bool = false) -> String {
        let stays = voiceLocal ? voiceStays : ""
        switch capture {
        case .screen:
            if recipients.isEmpty { return "Your screen, voice and app text stay on this Mac" }
            if voiceLocal {
                return active ? "Sending your screen and app text to \(list(recipients))\(stays)"
                    : "Shared with \(list(recipients)) when you ask: your screen and app text\(stays)"
            }
            return active ? "Sending your screen, voice and app text to \(list(recipients))"
                : "Shared with \(list(recipients)) when you ask: your screen, voice and app text"
        case .app:
            guard let app = targetApp, !app.isEmpty else { return "Private mode: pick an app to share in Settings" }
            if recipients.isEmpty { return "Private: only \(app), and it stays on this Mac" }
            return active ? "Private: sending only \(app) to \(list(recipients))\(stays)"
                : "Private: \(app) only, shared with \(list(recipients)) when you ask\(stays)"
        }
    }
}
