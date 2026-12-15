import Foundation
import Testing
@testable import OpenSkydiveCore

@Suite struct DisclosureTests {
    @Test func firstRunTextNamesTheProvider() {
        #expect(Disclosure.firstRun(recipients: ["OpenAI"])
            == "OpenSkydive sends your screen, your voice and the text of the app you are using to OpenAI, while it is running.")
        #expect(Disclosure.firstRun(recipients: ["OpenRouter", "Google", "OpenAI"])
            == "OpenSkydive sends your screen, your voice and the text of the app you are using to OpenRouter, Google and OpenAI, while it is running.")
        #expect(Disclosure.firstRun(recipients: []).contains("on this Mac only"))
    }

    @Test func voiceThatStaysOnTheMacIsNotListedAsSent() {
        #expect(Disclosure.firstRun(recipients: ["OpenAI"], voiceLocal: true)
            == "OpenSkydive sends your screen and the text of the app you are using to OpenAI, while it is running. Your voice stays on this Mac.")
        // Live is refused while voice stays local, so its company is not a recipient.
        #expect(Disclosure.recipients(provider: "Anthropic", liveProvider: "gemini-live:gemini-4-live", openAIKey: true, voiceLocal: true)
            == ["Anthropic", "OpenAI"])
        #expect(Disclosure.recipients(provider: "Anthropic", liveProvider: "gemini-live:gemini-4-live", openAIKey: true)
            == ["Anthropic", "Google", "OpenAI"])
        #expect(Disclosure.indicator(capture: .screen, targetApp: nil, recipients: ["OpenAI"], voiceLocal: true)
            == "Sending your screen and app text to OpenAI; your voice stays on this Mac")
        #expect(Disclosure.indicator(capture: .app, targetApp: "Safari", recipients: ["OpenAI"], active: false, voiceLocal: true)
            == "Private: Safari only, shared with OpenAI when you ask; your voice stays on this Mac")
        #expect(!Disclosure.indicator(capture: .screen, targetApp: nil, recipients: ["OpenAI"], voiceLocal: true).contains("voice and"))
    }

    @Test func localVoiceWorksWithConsentAndNamedCompanies() {
        // OpenAI stays named with its key saved even with local voice: the safety check uses it.
        #expect(Disclosure.recipients(provider: "Anthropic", liveProvider: nil, openAIKey: true, voiceLocal: true)
            == ["Anthropic", "OpenAI"])
        // The ChatGPT plan and a remote Ollama are still named (#53).
        #expect(Disclosure.recipients(provider: "OpenAI", model: "gpt-6-luna", liveProvider: nil, openAIKey: false, voiceLocal: true)
            == ["OpenAI"])
        #expect(Disclosure.recipients(provider: "Local", liveProvider: "gemini-live:x", openAIKey: false,
                                      localBaseURL: "http://gpu-box.lan:11434/v1", voiceLocal: true)
            == ["the Ollama server at gpu-box.lan"])
        // Consent: what was accepted with local voice covers the same set; once the
        // brain no longer reports local voice and Live is on, its company is new and asked for.
        var consent = Disclosure.Consent()
        let local = Disclosure.recipients(provider: "Anthropic", liveProvider: "gemini-live:x", openAIKey: false, voiceLocal: true)
        consent.accept(local)
        #expect(consent.covers(local))
        let cloud = Disclosure.recipients(provider: "Anthropic", liveProvider: "gemini-live:x", openAIKey: false)
        #expect(!consent.covers(cloud) && consent.unaccepted(cloud) == ["Google"])
        // The setup-level first run passes it through.
        #expect(Disclosure.firstRun(provider: "Anthropic", model: nil, liveProvider: "gemini-live:x", liveOn: true,
                                    openAIKey: false, voiceLocal: true)
            == "OpenSkydive sends your screen and the text of the app you are using to Anthropic, while it is running. Your voice stays on this Mac.")
        #expect(Disclosure.firstRun(provider: "Anthropic", model: nil, liveProvider: "gemini-live:x", liveOn: true, openAIKey: false)
            .contains("to Anthropic and Google"))
    }

    @Test func localVoiceAndMemoryBothShow() {
        let both = Disclosure.firstRun(recipients: ["OpenAI"], voiceLocal: true, memoryOn: true)
        #expect(both == "OpenSkydive sends your screen and the text of the app you are using to OpenAI, while it is running. Your voice stays on this Mac. "
            + Disclosure.memorySent)
        #expect(!both.contains("your voice and"))
        // The setup-level overload passes both through.
        #expect(Disclosure.firstRun(provider: "Anthropic", model: nil, liveProvider: "gemini-live:x", liveOn: true,
                                    openAIKey: false, voiceLocal: true, memoryOn: true)
            == "OpenSkydive sends your screen and the text of the app you are using to Anthropic, while it is running. Your voice stays on this Mac. "
            + Disclosure.memorySent)
    }

    @Test func firstRunMentionsMemoryOnlyWhenOn() {
        let off = Disclosure.firstRun(recipients: ["OpenAI"], memoryOn: false)
        let on = Disclosure.firstRun(recipients: ["OpenAI"], memoryOn: true)
        #expect(off == Disclosure.firstRun(recipients: ["OpenAI"]))  // unchanged when off
        #expect(!off.contains("Memory"))
        #expect(on == off + " " + Disclosure.memorySent)
        #expect(on.contains("recent tasks and stated preferences") && on.contains("~/.openskydive"))
        // A model on this Mac: memory stays there too.
        let local = Disclosure.firstRun(recipients: [], memoryOn: true)
        #expect(local.hasSuffix(Disclosure.memoryLocal))
        #expect(local.contains("stay on this Mac"))
    }

    @Test func recipientsAreEveryCompanyThatGetsData() {
        // Planner, Live model and OpenAI (speech-to-text, safety check), once each.
        #expect(Disclosure.recipients(provider: "OpenAI", liveProvider: "openai-realtime:gpt-realtime", openAIKey: true) == ["OpenAI"])
        #expect(Disclosure.recipients(provider: "OpenRouter", liveProvider: "gemini-live:gemini-4-live", openAIKey: true)
            == ["OpenRouter", "Google", "OpenAI"])
        #expect(Disclosure.recipients(provider: "Anthropic", liveProvider: nil, openAIKey: false) == ["Anthropic"])
        #expect(Disclosure.recipients(provider: "DeepSeek", model: "deepseek-flash", liveProvider: nil, openAIKey: false) == ["DeepSeek"])
        // Local and Demo models keep frames on the Mac.
        #expect(Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false).isEmpty)
        #expect(Disclosure.recipients(provider: "Demo", liveProvider: nil, openAIKey: true) == ["OpenAI"])
        #expect(Disclosure.list(["A", "B"]) == "A and B")
    }

    /// The Live model's company is named only while Live is on: the Demo model
    /// with Live off must not say the screen goes to Google.
    @Test func firstRunNamesTheLiveModelOnlyWhileLiveIsOn() {
        let demoLiveOff = Disclosure.firstRun(provider: "Demo", model: "demo", liveProvider: "gemini-live:gemini-4-live",
                                              liveOn: false, openAIKey: false)
        #expect(!demoLiveOff.contains("Google") && demoLiveOff.contains("on this Mac only"))
        #expect(Disclosure.firstRun(provider: "Demo", model: "demo", liveProvider: "gemini-live:gemini-4-live",
                                    liveOn: true, openAIKey: false).contains("to Google,"))
        #expect(Disclosure.firstRun(provider: "OpenAI", model: "gpt-6-luna", liveProvider: "gemini-live:gemini-4-live",
                                    liveOn: false, openAIKey: true)
            == "OpenSkydive sends your screen, your voice and the text of the app you are using to OpenAI, while it is running.")
        #expect(Disclosure.firstRun(provider: "Anthropic", model: nil, liveProvider: "gemini-live:gemini-4-live",
                                    liveOn: true, openAIKey: false).contains("to Anthropic and Google,"))
    }

    /// The ChatGPT plan sends screenshots to OpenAI through the Codex CLI, with
    /// no OpenAI key saved: it must never read as "stays on this Mac".
    @Test func chatGPTPlanNamesOpenAIWithoutAKey() {
        #expect(Disclosure.company(vendor: "chatgpt") == "OpenAI" && Disclosure.company(vendor: "codex") == "OpenAI")
        #expect(Disclosure.recipients(provider: ChatGPTPlan.providerName, liveProvider: nil, openAIKey: false) == ["OpenAI"])
        let text = Disclosure.firstRun(provider: ChatGPTPlan.providerName, model: nil, liveProvider: "gemini-live:gemini-4-live",
                                       liveOn: false, openAIKey: false)
        #expect(text == "OpenSkydive sends your screen, your voice and the text of the app you are using to OpenAI, while it is running.")
        #expect(Disclosure.menuBarTitle(capture: .screen, targetApp: nil,
                                        recipients: Disclosure.recipients(provider: ChatGPTPlan.providerName, liveProvider: nil,
                                                                          openAIKey: false)) == "Screen → OpenAI")
    }

    /// Picking DeepSeek (planner, and push to talk when no OpenAI key is
    /// saved) adds DeepSeek: nothing goes there until the user agrees to a
    /// disclosure that names it.
    @Test func switchingToDeepSeekAsksAgainAndNamesIt() {
        var consent = Disclosure.Consent()
        consent.accept(Disclosure.recipients(provider: "OpenAI", liveProvider: nil, openAIKey: true))
        let deepseek = Disclosure.recipients(provider: "DeepSeek", model: "deepseek-flash", liveProvider: nil, openAIKey: false)
        #expect(deepseek == ["DeepSeek"])
        #expect(!consent.covers(deepseek) && consent.unaccepted(deepseek) == ["DeepSeek"])
        #expect(Disclosure.newRecipientsLine(consent.unaccepted(deepseek)) == "New since you last agreed: DeepSeek.")
        // With an OpenAI key saved, push to talk and the safety check use OpenAI: both named.
        #expect(Disclosure.recipients(provider: "DeepSeek", model: nil, liveProvider: nil, openAIKey: true) == ["DeepSeek", "OpenAI"])
        // A DeepSeek model routed through OpenRouter names both.
        #expect(Disclosure.recipients(provider: "OpenRouter", model: "deepseek/deepseek-chat", liveProvider: nil, openAIKey: false)
            == ["OpenRouter (DeepSeek model)"])
    }

    /// Turning Live on adds the Live model's company: the accepted set does
    /// not cover it, so the app asks again and names who is new.
    @Test func liveOnAddsGoogleAndAsks() {
        var consent = Disclosure.Consent()
        let liveOff = Disclosure.recipients(provider: "OpenAI", liveProvider: nil, openAIKey: false)
        let liveOn = Disclosure.recipients(provider: "OpenAI", liveProvider: "gemini-live:gemini-4-live", openAIKey: false)
        #expect(!consent.covers(liveOff))  // first run: always asks
        consent.accept(liveOff)
        #expect(consent.covers(liveOff))
        #expect(!consent.covers(liveOn) && consent.unaccepted(liveOn) == ["Google"])
        #expect(Disclosure.newRecipientsLine(consent.unaccepted(liveOn)) == "New since you last agreed: Google.")
        consent.accept(liveOn)
        #expect(consent.covers(liveOn) && consent.covers(liveOff))
        #expect(Disclosure.newRecipientsLine([]) == nil)
        // The Demo model with Live off sends nothing, but the first run still asks once.
        var demo = Disclosure.Consent()
        let demoOff = Disclosure.recipients(provider: "Demo", liveProvider: nil, openAIKey: false)
        #expect(demoOff.isEmpty && !demo.covers(demoOff))
        demo.accept(demoOff)
        #expect(demo.covers(demoOff))
        #expect(!demo.covers(Disclosure.recipients(provider: "Demo", liveProvider: "gemini-live:gemini-4-live", openAIKey: false)))
    }

    /// Switching to a new company asks; switching back to one already
    /// accepted does not.
    @Test func switchingBackToAnAcceptedCompanyDoesNotAsk() {
        var consent = Disclosure.Consent()
        let openAI = Disclosure.recipients(provider: "OpenAI", liveProvider: nil, openAIKey: false)
        let anthropic = Disclosure.recipients(provider: "Anthropic", liveProvider: nil, openAIKey: false)
        consent.accept(openAI)
        #expect(!consent.covers(anthropic) && consent.unaccepted(anthropic) == ["Anthropic"])
        consent.accept(anthropic)
        #expect(consent.covers(openAI))  // back to OpenAI: no new disclosure
        #expect(consent.covers(anthropic))
        #expect(consent.stored == ["Anthropic", "OpenAI"])
    }

    /// Accepted "on this Mac only" with the Demo model, then switched to
    /// OpenAI: a new company, so the app asks before anything goes there.
    @Test func demoToOpenAIAsks() {
        var consent = Disclosure.Consent()
        consent.accept(Disclosure.recipients(provider: "Demo", liveProvider: nil, openAIKey: false))
        let openAI = Disclosure.recipients(provider: "OpenAI", model: "gpt-6-luna", liveProvider: nil, openAIKey: false)
        #expect(!consent.covers(openAI) && consent.unaccepted(openAI) == ["OpenAI"])
        // Saving an OpenAI key (speech-to-text, safety check) also adds OpenAI.
        #expect(!consent.covers(Disclosure.recipients(provider: "Demo", liveProvider: nil, openAIKey: true)))
    }

    /// The Local model stays "on this Mac" only when Ollama listens on a
    /// loopback address; any other host is named.
    @Test func nonLoopbackOllamaIsNotThisMac() {
        #expect(Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false).isEmpty)
        for url in ["http://localhost:11434/v1", "http://127.0.0.1:11434/v1", "http://[::1]:11434/v1"] {
            #expect(Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false, localBaseURL: url).isEmpty)
        }
        let remote = Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false,
                                           localBaseURL: "https://gpu-box.example.net/v1")
        #expect(remote == ["the Ollama server at gpu-box.example.net"])
        #expect(Disclosure.firstRun(recipients: remote).contains("to the Ollama server at gpu-box.example.net,"))
        #expect(!Disclosure.firstRun(recipients: remote).contains("this Mac"))
        #expect(Disclosure.recipients(provider: "Local", liveProvider: nil, openAIKey: false,
                                      localBaseURL: "http://192.168.1.20:11434/v1") == ["the Ollama server at 192.168.1.20"])
        #expect(!Disclosure.isLoopback(host: "127.example.com") && Disclosure.isLoopback(host: "127.0.0.2"))
        // A remote Ollama is a new recipient: accepting "this Mac" does not cover it.
        var consent = Disclosure.Consent()
        consent.accept([])
        #expect(!consent.covers(remote))
        // Where the brain reads it: the variable first, then the config file.
        let toml = "provider = \"ollama:x\"\n[base_urls]\nollama = \"http://gpu-box.example.net:11434/v1\" # remote\n"
        #expect(Disclosure.ollamaBaseURL(env: [:], configText: toml) == "http://gpu-box.example.net:11434/v1")
        #expect(Disclosure.ollamaBaseURL(env: ["OPENSKYDIVE_OLLAMA_BASE_URL": "http://10.0.0.5/v1"], configText: toml)
            == "http://10.0.0.5/v1")
        #expect(Disclosure.ollamaBaseURL(env: [:], configText: "base_urls.ollama = 'http://h/v1'\n") == "http://h/v1")
        #expect(Disclosure.ollamaBaseURL(env: [:], configText: "[base_urls]\nopenai = \"x\"\n") == nil)
        #expect(Disclosure.ollamaBaseURL(env: [:], configText: nil) == nil)
    }

    /// Stored as the accepted set; an install that accepted the old plain
    /// flag counts as accepted for the current recipients (Live off).
    @Test func consentLoadsTheSetOrMigratesTheOldFlag() {
        #expect(Disclosure.Consent.load(stored: ["OpenAI"], legacyAccepted: true, legacyRecipients: { ["X"] }).stored == ["OpenAI"])
        let migrated = Disclosure.Consent.load(stored: nil, legacyAccepted: true, legacyRecipients: { ["OpenAI"] })
        #expect(migrated.covers(["OpenAI"]))
        #expect(!migrated.covers(["OpenAI", "Google"]))  // Live on still asks
        #expect(Disclosure.Consent.load(stored: nil, legacyAccepted: false, legacyRecipients: { ["OpenAI"] }).accepted == nil)
        #expect(Disclosure.Consent.load(stored: [], legacyAccepted: false, legacyRecipients: { [] }).covers([]))
    }

    /// A router passes the request to another company: name both.
    @Test func routedModelsNameTheModelsCompany() {
        #expect(Disclosure.recipients(provider: "OpenRouter", model: "google/gemini-3.1-flash-lite", liveProvider: nil, openAIKey: false)
            == ["OpenRouter (Google model)"])
        #expect(Disclosure.recipients(provider: "OpenRouter", model: "anthropic/claude-haiku-5.5",
                                      liveProvider: "gemini-live:gemini-4-live", openAIKey: true)
            == ["OpenRouter (Anthropic model)", "Google", "OpenAI"])
        #expect(Disclosure.plannerName(provider: "OpenRouter", model: "someone-new/model") == "OpenRouter")
        #expect(Disclosure.plannerName(provider: "OpenAI", model: "gpt-6-luna") == "OpenAI")
        #expect(Disclosure.plannerName(provider: "Local", model: "qwen/qwen2.5vl") == nil)  // stays on the Mac
        #expect(Disclosure.firstRun(recipients: ["OpenRouter (Google model)", "OpenAI"])
            == "OpenSkydive sends your screen, your voice and the text of the app you are using to OpenRouter (Google model) and OpenAI, while it is running.")
    }

    /// Idle: frames stay with the brain on this Mac until you ask.
    @Test func idleIndicatorSaysSharedWhenYouAsk() {
        #expect(Disclosure.menuBarTitle(capture: .screen, targetApp: nil, recipients: ["OpenAI"], active: false)
            == "Shared with OpenAI when you ask")
        #expect(Disclosure.menuBarTitle(capture: .app, targetApp: "Safari", recipients: ["OpenAI", "Google"], active: false)
            == "Shared with OpenAI and Google when you ask")
        #expect(Disclosure.indicator(capture: .screen, targetApp: nil, recipients: ["OpenAI"], active: false)
            .hasPrefix("Shared with OpenAI when you ask"))
        #expect(!Disclosure.indicator(capture: .screen, targetApp: nil, recipients: ["OpenAI"], active: false).contains("Sending"))
        #expect(Disclosure.menuBarTitle(capture: .app, targetApp: nil, recipients: ["OpenAI"]) == "Private: no app picked")
        #expect(Disclosure.menuBarTitle(capture: .screen, targetApp: nil, recipients: []) == "Stays on this Mac")
    }

    @Test func indicatorSaysWhatAndToWhom() {
        #expect(Disclosure.indicator(capture: .screen, targetApp: nil, recipients: ["OpenAI"])
            == "Sending your screen, voice and app text to OpenAI")
        #expect(Disclosure.indicator(capture: .app, targetApp: "Safari", recipients: ["OpenAI", "Google"])
            == "Private: sending only Safari to OpenAI and Google")
        #expect(Disclosure.indicator(capture: .app, targetApp: nil, recipients: ["OpenAI"]).contains("pick an app"))
        #expect(Disclosure.indicator(capture: .screen, targetApp: nil, recipients: []) == "Your screen, voice and app text stay on this Mac")
        #expect(Disclosure.menuBarTitle(capture: .screen, targetApp: nil, recipients: ["OpenAI", "Google"]) == "Screen → OpenAI, Google")
        #expect(Disclosure.menuBarTitle(capture: .app, targetApp: "Safari", recipients: ["OpenAI"]) == "Safari → OpenAI")
    }

    @Test func sessionCreateCarriesCaptureAndConfirmations() throws {
        let d = DisplayInfo(id: 1, widthPt: 100, heightPt: 100, scale: 2, originX: 0, originY: 0)
        let screen = try JSONSerialization.jsonObject(with: JSONEncoder().encode(
            SessionCreate(displays: [d], mode: .background, inputBackend: "ax+pid"))) as? [String: Any]
        #expect(screen?["capture"] as? String == "screen")
        #expect(screen?["confirmations"] == nil)  // default on: not sent
        let priv = try JSONSerialization.jsonObject(with: JSONEncoder().encode(
            SessionCreate(displays: [d], mode: .background, inputBackend: "ax+pid", targetApp: "FixtureApp",
                          capture: .app, confirmations: false))) as? [String: Any]
        #expect(priv?["capture"] as? String == "app")
        #expect(priv?["confirmations"] as? Bool == false)
    }
}
