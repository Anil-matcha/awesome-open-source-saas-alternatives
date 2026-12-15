import AppKit
import OpenSkydiveClient
import OpenSkydiveCore
import SwiftUI

/// First run: seven screens, one idea each (OpenSkydiveCore `OnboardingFlow`
/// holds the order and the gates). 720 x 660, hidden title bar.
///
/// Gates kept from before: nothing is captured or sent before the disclosure
/// is accepted for everyone who would receive data (`AppState.connect()`
/// still refuses on its own), Skip never passes the disclosure or the
/// permissions page, and the only step that can send (a dry run on your own
/// screen) needs the consent at that moment.
struct OnboardingView: View {
    @ObservedObject var state: AppState
    @StateObject var perms = PermissionsModel()
    @StateObject var mic = MicrophonePermission()
    @State var flow: OnboardingFlow
    @State var keyDraft = KeychainDraft()
    @State var apps: [String] = []
    @State var guide: GuidePhase
    @State var guideTask: Task<Void, Never>?
    @State var launchAtLogin = false
    @State var launchNote: String?
    @Environment(\.accessibilityReduceMotion) var reduceMotion
    @Environment(\.colorScheme) var scheme
    @Environment(\.onboardingStatic) var isStatic
    @ScaledMetric(relativeTo: .largeTitle) var titleSize: CGFloat = 32
    @ScaledMetric(relativeTo: .title3) var subtitleSize: CGFloat = 16
    /// Screenshots only: Accessibility, Screen Recording, Microphone as shown.
    var previewGrants: [Bool]?
    var finish: () -> Void

    static let size = CGSize(width: 720, height: 700)
    static let heroHeight: CGFloat = 168

    init(state: AppState, flow: OnboardingFlow = OnboardingFlow(), guide: GuidePhase = .idle,
         previewGrants: [Bool]? = nil, finish: @escaping () -> Void = {}) {
        self.state = state
        _flow = State(initialValue: flow)
        _guide = State(initialValue: guide)
        self.previewGrants = previewGrants
        self.finish = finish
    }

    var facts: OnboardingFlow.Facts { OnboardingFlow.Facts(consentCovered: state.disclosureAccepted) }

    var body: some View {
        ZStack {
            OB.surface
            Group {
                if flow.step == .welcome { welcome } else { stepPage }
            }
            .id(flow.step)
            .transition(pageTransition)
        }
        .frame(width: Self.size.width, height: Self.size.height)
        .ignoresSafeArea()
        .onAppear {
            perms.poll()
            mic.refresh()
            apps = SettingsView.appChoices(state.privateApp)
            launchAtLogin = state.loginItem.isOn
            launchNote = state.loginItem.note
        }
        .onDisappear {
            perms.stopPolling()
            guideTask?.cancel()
            state.testVoice?.stop()
        }
        // Back from System Settings: pick up a switch turned on there.
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            mic.refresh()
            perms.refresh()
        }
    }

    var pageTransition: AnyTransition {
        reduceMotion ? .opacity
            : .asymmetric(insertion: .move(edge: .trailing).combined(with: .opacity),
                          removal: .move(edge: .leading).combined(with: .opacity))
    }

    var pageAnimation: Animation {
        reduceMotion ? .easeOut(duration: 0.15) : .spring(response: 0.5, dampingFraction: 0.88)
    }

    // MARK: - Moves

    func move(_ change: (inout OnboardingFlow) -> Bool) {
        var f = flow
        guard change(&f) else { return }
        if f.finished { complete(); return }
        withAnimation(pageAnimation) { flow = f }
    }

    func primary() {
        switch flow.step {
        case .share:
            state.acceptDisclosure()
            move { $0.next(facts) }
        default:
            move { $0.next(facts) }
        }
    }

    func complete() {
        guideTask?.cancel()
        state.testVoice?.stop()
        state.onboarded = true
        finish()
    }

    var primaryTitle: String {
        switch flow.step {
        case .welcome: return "Get started"
        case .share: return "I understand"
        case .firstTry: return "Done"
        default: return "Continue"
        }
    }

    var primaryEnabled: Bool {
        switch flow.step {
        case .share: return !(state.captureMode == .app && state.sharedApp == nil)
        case .firstTry: return flow.canFinish(facts)
        default: return true
        }
    }

    var primaryHint: String {
        switch flow.step {
        case .share: return "Agrees to what is sent and to whom, then goes to Permissions. Nothing is sent before this."
        case .firstTry: return "Finishes setup. You can change all of this in Settings."
        default: return "Goes to \(OnboardingStep(rawValue: flow.step.rawValue + 1)?.name ?? "the next step")"
        }
    }

    // MARK: - Layout

    var welcome: some View {
        ZStack {
            OB.sky(scheme)
            WelcomeArt(reduceMotion: reduceMotion || isStatic).accessibilityHidden(true)
            VStack(spacing: 0) {
                Spacer(minLength: 0)
                Text("OpenSkydive")
                    .font(.system(size: titleSize * 1.75, weight: .bold)).tracking(-1.5)
                    .foregroundStyle(OB.heroInk)
                    .obLabel("OpenSkydive")
                    .accessibilityAddTraits(.isHeader)
                Text("Say what you want done.\nOpenSkydive sees your screen and does it.")
                    .font(.system(size: subtitleSize * 1.35, weight: .medium))
                    .multilineTextAlignment(.center)
                    .foregroundStyle(OB.heroInk)
                    .padding(.top, 10)
                    .fixedSize(horizontal: false, vertical: true)
                Button(primaryTitle) { primary() }
                    .buttonStyle(OBPrimaryButton())
                    .keyboardShortcut(.defaultAction)
                    .obControl(primaryTitle, hint: "Starts setup: six short steps. Return also does this.")
                    .padding(.top, 28)
                Spacer(minLength: 0)
                Text("Six short steps. Change anything later in Settings.")
                    .font(.system(.callout, weight: .medium)).foregroundStyle(OB.heroInk)
                    .padding(.bottom, 26)
            }
            .padding(.horizontal, 48)
            .padding(.top, 150)
        }
    }

    /// The model page carries the most; its sky band is shorter.
    var heroHeight: CGFloat { flow.step == .model ? 124 : Self.heroHeight }

    var stepPage: some View {
        VStack(spacing: 0) {
            hero.frame(height: heroHeight).frame(maxWidth: .infinity).clipped().accessibilityHidden(true)
            progress.padding(.horizontal, 40).padding(.top, 16)
            scrolling {
                VStack(alignment: .leading, spacing: 0) {
                    header
                    stepBody.padding(.top, 16)
                }
                .padding(.horizontal, 40)
                .padding(.top, 12)
                .padding(.bottom, 12)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            Rectangle().fill(OB.line).frame(height: 1).accessibilityHidden(true)
            footer.padding(.horizontal, 40).padding(.vertical, 14)
        }
    }

    /// A ScrollView in the app (large text never clips); plain in the PNG
    /// renderer, which cannot draw AppKit-backed views.
    @ViewBuilder func scrolling<C: View>(@ViewBuilder _ content: () -> C) -> some View {
        if isStatic {
            content().frame(minHeight: 0, maxHeight: .infinity, alignment: .top).clipped()
        } else {
            ScrollView { content() }.frame(maxHeight: .infinity)
        }
    }

    var progress: some View {
        HStack(spacing: 12) {
            HStack(spacing: 5) {
                ForEach(OnboardingStep.allCases.dropFirst(), id: \.self) { s in
                    Capsule()
                        .fill(s <= flow.step ? OB.action : OB.line)
                        .frame(width: s == flow.step ? 28 : 14, height: 5)
                }
            }
            Text("\(flow.step.rawValue) of \(OnboardingFlow.count - 1)  ·  \(flow.step.name)")
                .font(.system(.callout, weight: .semibold)).foregroundStyle(OB.ink2)
            Spacer()
        }
        .accessibilityElement(children: .ignore)
        .obLabel("Step \(flow.step.rawValue) of \(OnboardingFlow.count - 1): \(flow.step.name)")
    }

    var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(copy.title)
                .font(.system(size: titleSize, weight: .bold)).tracking(-0.6)
                .foregroundStyle(OB.ink)
                .fixedSize(horizontal: false, vertical: true)
                .obLabel(copy.title)
                .accessibilityAddTraits(.isHeader)
            Text(copy.subtitle)
                .font(.system(size: subtitleSize))
                .foregroundStyle(OB.ink2)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    var footer: some View {
        HStack(spacing: 14) {
            if flow.canGoBack {
                Button { move { $0.back() } } label: {
                    Label("Back", systemImage: "chevron.left").labelStyle(.titleAndIcon)
                }
                .buttonStyle(OBTextButton())
                .keyboardShortcut(.cancelAction)
                .obControl("Back", hint: "Goes to the previous step. Esc also goes back.")
            }
            Spacer()
            if let note = footerNote {
                Text(note).font(.system(.callout, weight: .medium)).foregroundStyle(OB.ink2)
            }
            if flow.canSkip {
                Button("Skip") { move { $0.skip(facts) } }
                    .buttonStyle(OBTextButton())
                    .obControl("Skip", hint: skipHint)
            }
            Button(primaryTitle) { primary() }
                .buttonStyle(OBPrimaryButton())
                .keyboardShortcut(.defaultAction)
                .disabled(!primaryEnabled)
                .obControl(primaryTitle, hint: primaryHint + ". Return also does this.")
        }
    }

    var skipHint: String {
        if let target = flow.skipTarget(facts) { return "Keeps the defaults and goes to \(target.name)" }
        return "Keeps the defaults and finishes setup"
    }

    var footerNote: String? {
        switch flow.step {
        case .permissions: return "\(grantedCount) of 3 allowed"
        case .firstTry where !flow.canFinish(facts): return "Agree to what is sent first"
        default: return nil
        }
    }

    // MARK: - Copy

    struct Copy { let title, subtitle: String }

    var copy: Copy {
        switch flow.step {
        case .welcome: return Copy(title: "OpenSkydive", subtitle: "")
        case .model: return Copy(title: "Pick your model", subtitle: "It plans every step. Each option says who gets your data.")
        case .share: return Copy(title: "What is sent, and to whom", subtitle: "Nothing leaves your Mac until you agree.")
        case .permissions: return Copy(title: "Let OpenSkydive see, hear and act", subtitle: "Each one opens the right page in System Settings.")
        case .voice: return Copy(title: "Talk to it", subtitle: "Answers appear written on screen. Speaking them is up to you.")
        case .modes: return Copy(title: "How it works with you", subtitle: "Background is the default. You can stop it any time.")
        case .firstTry: return Copy(title: "Try it safely", subtitle: "A practice app, right here. Nothing on your Mac is touched.")
        }
    }

    @ViewBuilder var stepBody: some View {
        switch flow.step {
        case .welcome: EmptyView()
        case .model: modelStep
        case .share: shareStep
        case .permissions: permissionsStep
        case .voice: voiceStep
        case .modes: modesStep
        case .firstTry: firstTryStep
        }
    }

    // MARK: - 2. Model

    enum ModelKind { case chatgpt, claude, openai, other, local, demo }
    static let otherProviders = ["OpenRouter", "Anthropic", "Gemini"]

    var kind: ModelKind {
        switch state.provider {
        case ChatGPTPlan.providerName: return .chatgpt
        case ClaudePlan.providerName: return .claude
        case "OpenAI": return .openai
        case "Local": return .local
        case "Demo": return .demo
        default: return .other
        }
    }

    var chosen: BrainLaunch.Provider { BrainLaunch.provider(named: state.provider) }
    var hasKey: Bool { chosen.keyAccount.map { state.keyIsSaved($0) } ?? true }

    /// Who receives data with this provider, from the same rule as the
    /// disclosure (Live off, as it is during setup).
    func dataLine(_ provider: String) -> String {
        let model = provider == state.provider ? state.model : BrainLaunch.provider(named: provider).defaultModel
        let r = Disclosure.recipients(provider: provider, model: model, liveProvider: nil,
                                      openAIKey: state.keyIsSaved("OPENAI_API_KEY"),
                                      localBaseURL: state.localBaseURL, voiceLocal: state.voiceStaysLocal)
        return r.isEmpty ? "Data stays on this Mac" : "Data goes to \(Disclosure.list(r))"
    }

    func pick(_ name: String) {
        let before = state.provider
        state.chooseModel(name)  // restarts a running brain (Run onboarding again)
        if state.provider != before { keyDraft = KeychainDraft() }
    }

    var otherName: String { kind == .other ? state.provider : "OpenRouter" }

    /// Under the Demo model. Not "nothing leaves this Mac": with a saved key,
    /// speech to text and the safety check still go to that company.
    static let demoLine = "Demo runs on this Mac and never acts. It shows a plan and where it would act. Pick a real model to get work done."

    @ViewBuilder var modelStep: some View {
        let cols = [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)]
        LazyVGrid(columns: cols, alignment: .leading, spacing: 12) {
            OBChoiceCard(icon: "bubble.left.and.text.bubble.right.fill", title: "ChatGPT plan",
                         line: state.chatgptSignIn.usable || kind == .chatgpt
                            ? "Your ChatGPT subscription, through the Codex CLI. No API key."
                            : state.chatgptSignIn.summary,
                         footnote: dataLine(ChatGPTPlan.providerName), selected: kind == .chatgpt,
                         enabled: kind == .chatgpt || state.chatgptSignIn.usable) { pick(ChatGPTPlan.providerName) }
                .disabled(kind != .chatgpt && !state.chatgptSignIn.usable)
            OBChoiceCard(icon: "sparkles", title: "Claude plan",
                         line: state.claudeSignIn.usable || kind == .claude
                            ? "Your Claude subscription, through the Claude Code CLI. No API key."
                            : state.claudeSignIn.summary,
                         footnote: dataLine(ClaudePlan.providerName), selected: kind == .claude,
                         enabled: kind == .claude || state.claudeSignIn.usable) { pick(ClaudePlan.providerName) }
                .disabled(kind != .claude && !state.claudeSignIn.usable)
            OBChoiceCard(icon: "key.fill", title: "OpenAI key", line: "Your own API key, kept in the Keychain.",
                         footnote: dataLine("OpenAI"), selected: kind == .openai) { pick("OpenAI") }
            OBChoiceCard(icon: "square.grid.2x2.fill", title: "Other providers", line: "OpenRouter, Anthropic or Gemini, with your key.",
                         footnote: dataLine(otherName), selected: kind == .other) { pick(otherName) }
            OBChoiceCard(icon: "desktopcomputer", title: "Fully local", line: "Ollama on this Mac. No key, no cloud.",
                         footnote: dataLine("Local"), selected: kind == .local) { pick("Local") }
        }
        modelDetail.padding(.top, 14)
            // Look for a signed-in Codex CLI only when this page shows (runs `codex login status`).
            .onAppear {
                if !isStatic {
                    if state.chatgptSignIn == .unchecked { state.checkChatGPTPlan() }
                    if state.claudeSignIn == .unchecked { state.checkClaudePlan() }
                }
            }
    }

    @ViewBuilder var modelDetail: some View {
        VStack(alignment: .leading, spacing: 10) {
            switch kind {
            case .chatgpt:
                HStack(spacing: 10) {
                    OBStatusTag(on: state.chatgptSignIn.usable, onText: "Signed in", offText: "Not signed in")
                    Text(state.chatgptSignIn.summary).font(.callout).foregroundStyle(OB.ink2)
                    Button("Check again") { state.checkChatGPTPlan() }.buttonStyle(OBTextButton(accent: true))
                        .obControl("Check again", hint: "Asks the Codex CLI again whether it is signed in")
                }
            case .claude:
                HStack(spacing: 10) {
                    OBStatusTag(on: state.claudeSignIn.usable, onText: "Signed in", offText: "Not signed in")
                    Text(state.claudeSignIn.summary).font(.callout).foregroundStyle(OB.ink2)
                    Button("Check again") { state.checkClaudePlan() }.buttonStyle(OBTextButton(accent: true))
                        .obControl("Check again", hint: "Asks the Claude Code CLI again whether it is signed in")
                }
            case .openai, .other:
                if kind == .other {
                    OBSegments(label: "Provider", options: Self.otherProviders.map { ($0, $0) },
                               selection: Binding(get: { state.provider }, set: { pick($0) }))
                }
                keyRow
            case .local:
                Text("Install Ollama and pull the model once. OpenSkydive never downloads it for you.")
                    .font(.callout).foregroundStyle(OB.ink2)
            case .demo:
                HStack(spacing: 10) {
                    OBStatusTag(on: true, onText: "Demo model")
                    Text(Self.demoLine).font(.callout).foregroundStyle(OB.ink2)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            HStack(spacing: 10) {
                if kind == .openai || kind == .other || kind == .local { modelRow }
                Spacer(minLength: 0)
                if kind != .demo {
                    Button("Just looking? Use the Demo model") { pick("Demo") }
                        .buttonStyle(OBTextButton(accent: true))
                        .obControl("Just looking? Use the Demo model", hint: "A scripted model with no key and no network, for a first look")
                }
            }
        }
    }

    @ViewBuilder var keyRow: some View {
        if let account = chosen.keyAccount {
            HStack(spacing: 10) {
                if hasKey && !keyDraft.replacing {
                    OBStatusTag(on: true, onText: "Key saved in Keychain")
                    Button("Replace") { keyDraft.beginReplacement() }.buttonStyle(OBTextButton(accent: true))
                        .obControl("Replace key", hint: "Paste a new \(chosen.name) key")
                } else {
                    Group {
                        if isStatic {
                            OBFieldLook(text: "Paste your \(chosen.name) key", placeholder: true)
                        } else {
                            SecureField("Paste your \(chosen.name) key", text: $keyDraft.value)
                                .textFieldStyle(.roundedBorder).font(.body)
                                .onSubmit(saveKey)
                        }
                    }
                    .obControl("\(chosen.name) API key", hint: "Saved to the login Keychain, never to a file. Return saves it.")
                    Button("Save key", action: saveKey).buttonStyle(OBSecondaryButton()).disabled(!keyDraft.canSave)
                        .obControl("Save key", hint: "Saves the key to the login Keychain")
                }
            }
            if keyDraft.saveFailed {
                Label("Could not save to Keychain. Try again.", systemImage: "exclamationmark.triangle.fill")
                    .font(.callout).foregroundStyle(OB.ink)
            }
            Text("Get one at \(chosen.keyHint). Kept as \(account) in your login Keychain.")
                .font(.callout).foregroundStyle(OB.ink2)
        }
    }

    var modelRow: some View {
        HStack(spacing: 10) {
            Text("Model").font(.system(.callout, weight: .semibold)).foregroundStyle(OB.ink2)
            Group {
                if isStatic {
                    OBFieldLook(text: state.model, mono: true).frame(width: 220)
                } else {
                    TextField("Model", text: $state.model).font(.system(.body, design: .monospaced))
                        .textFieldStyle(.roundedBorder).frame(width: 220)
                        .onSubmit { state.applyBrainSettings() }  // as in Settings: a running brain picks it up
                }
            }
            .obControl("Model name", hint: "The model id for \(chosen.name). The default is fine.")
        }
    }

    func saveKey() {
        guard let account = chosen.keyAccount else { return }
        if keyDraft.save(using: { KeychainStore.save($0, account: account) }) {
            state.keySaved(account: account)
        }
    }

    // MARK: - 3. What is sent

    @ViewBuilder var shareStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            // The disclosure itself, word for word (Disclosure.firstRun).
            Text(state.disclosureText)
                .font(.system(.title3, weight: .medium)).foregroundStyle(OB.ink)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
                .obLabel(state.disclosureText)
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 14).fill(OB.card))
                .overlay(alignment: .leading) {
                    RoundedRectangle(cornerRadius: 2).fill(OB.action).frame(width: 4).padding(.vertical, 14)
                        .accessibilityHidden(true)
                }
            if let new = state.disclosureNewLine {
                Label(new, systemImage: "exclamationmark.circle.fill")
                    .font(.system(.body, weight: .semibold)).foregroundStyle(OB.ink)
            }
            HStack(spacing: 12) {
                Text("Share").font(.system(.callout, weight: .semibold)).foregroundStyle(OB.ink2)
                OBSegments(label: "Share", options: [(CaptureMode.screen, "Whole screen"), (CaptureMode.app, "Private mode: one app")],
                           selection: $state.captureMode)
            }
            if state.captureMode == .app {
                privateAppRow
                Text(state.sendingText + ".").font(.callout).foregroundStyle(OB.ink2)
            } else {
                Text(Disclosure.privateModeHint + " Turn it on here or later in Settings > Privacy.")
                    .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    var privateAppRow: some View {
        HStack(spacing: 10) {
            Text("App to share").font(.system(.callout, weight: .semibold)).foregroundStyle(OB.ink2)
            Group {
                if isStatic {
                    OBFieldLook(text: state.privateApp.isEmpty ? "Pick an app" : state.privateApp, placeholder: state.privateApp.isEmpty,
                                menu: true).frame(width: 220)
                } else {
                    Picker("App to share", selection: $state.privateApp) {
                        Text("Pick an app").tag("")
                        ForEach(apps, id: \.self) { Text($0).tag($0) }
                    }
                    .labelsHidden().frame(width: 220)
                }
            }
            .obControl("App to share in Private mode", hint: "Only this app's windows are sent. The rest is blacked out.")
        }
    }

    // MARK: - 4. Permissions

    var axGranted: Bool { previewGrants?[0] ?? perms.accessibility }
    var screenGranted: Bool { previewGrants?[1] ?? perms.screen }
    var micGranted: Bool { previewGrants?[2] ?? (mic.status == .authorized) }
    var grantedCount: Int { [axGranted, screenGranted, micGranted].filter { $0 }.count }

    @ViewBuilder var permissionsStep: some View {
        VStack(spacing: 10) {
            permissionRow(icon: "hand.tap.fill", name: "Accessibility",
                          why: "Press buttons and type for you. Stops the moment you touch the mouse.",
                          granted: axGranted, button: "Open Settings") {
                PermissionsModel.open("Privacy_Accessibility")
            }
            permissionRow(icon: "rectangle.dashed.badge.record", name: "Screen Recording",
                          why: "See your screen, so it knows where to click.",
                          granted: screenGranted, button: "Open Settings") {
                PermissionsModel.open("Privacy_ScreenCapture")
            }
            permissionRow(icon: "mic.fill", name: "Microphone",
                          why: "Hear you while you hold the talk keys.",
                          note: micNote,
                          granted: micGranted, button: mic.status == .notDetermined ? "Allow" : "Open Settings") {
                Task { await mic.resolve { PermissionsModel.open("Privacy_Microphone") } }
            }
            .disabled(mic.requesting)
        }
        Text("Not now? Continue, and turn them on later in Settings > Privacy.")
            .font(.callout).foregroundStyle(OB.ink2).padding(.top, 12)
    }

    var micNote: String? {
        switch mic.status {
        case .denied: return "Turn on OpenSkydive in Privacy & Security > Microphone."
        case .restricted: return "Your Mac restricts microphone access."
        default: return nil
        }
    }

    func permissionRow(icon: String, name: String, why: String, note: String? = nil, granted: Bool, button: String,
                       action: @escaping () -> Void) -> some View {
        HStack(spacing: 14) {
            Image(systemName: icon).font(.system(size: 17, weight: .semibold)).foregroundStyle(OB.ink)
                .frame(width: 40, height: 40)
                .background(RoundedRectangle(cornerRadius: 10).fill(OB.surface))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                Text(name).font(.system(.title3, weight: .semibold)).foregroundStyle(OB.ink)
                Text(why).font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
                if let note { Text(note).font(.system(.callout, weight: .semibold)).foregroundStyle(OB.ink) }
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 8)
            OBStatusTag(on: granted, onText: "Allowed", offText: "Not yet")
                .accessibilityElement(children: .ignore)
                .obLabel("\(name): \(granted ? "allowed" : "not allowed yet")")
            if !granted {
                Button(button, action: action).buttonStyle(OBSecondaryButton())
                    .obControl(button == "Allow" ? "Allow \(name)" : "Open System Settings for \(name)",
                               hint: button == "Allow" ? "macOS asks you once" : "Opens Privacy & Security > \(name). Turn on OpenSkydive there.")
            }
        }
        .padding(14)
        .background(RoundedRectangle(cornerRadius: 14).fill(OB.card))
        .overlay(RoundedRectangle(cornerRadius: 14).stroke(granted ? OB.ok : OB.line, lineWidth: granted ? 1.5 : 1))
    }

    // MARK: - 5. Voice

    @ViewBuilder var voiceStep: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 10) {
                Text("Hold").font(.system(.title3, weight: .semibold)).foregroundStyle(OB.ink)
                if state.companion.talk == .defaultTalk {
                    OBKeycap(text: "⌃ control")
                    Text("+").font(.title3).foregroundStyle(OB.ink2)
                    OBKeycap(text: "space")
                } else {
                    OBKeycap(text: state.companion.talk.display)
                }
                Text("to talk, in any app.").font(.system(.title3, weight: .semibold)).foregroundStyle(OB.ink)
            }
            .accessibilityElement(children: .ignore)
            .obLabel("Hold \(state.companion.talk.words) to talk, in any app. Change it in Settings > Shortcuts.")

            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 12) {
                    Text("Speech to text").font(.system(.body, weight: .semibold)).foregroundStyle(OB.ink).frame(width: 130, alignment: .leading)
                    OBSegments(label: "Speech to text", options: [(true, "On this Mac"), (false, "Cloud")],
                               selection: Binding(get: { state.voiceLocal }, set: { state.setVoiceLocal($0) }))
                }
                Text(state.voiceLocal
                     ? "Whisper on this Mac turns speech into text. Set it up once (README: Voice that stays on your Mac). Live stays off."
                     : "Your voice is sent with your request, to the companies on the previous screen.")
                    .font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
            }

            VStack(alignment: .leading, spacing: 10) {
                OBSwitch(title: "Also speak replies", detail: "Off by default. Answers are always written on screen; this reads them out loud too.",
                         isOn: $state.voiceOn, hint: "Turns spoken replies on or off. Answers stay written on screen either way.")
                if state.voiceOn {
                    HStack(spacing: 12) {
                        Text("Voice").font(.system(.body, weight: .semibold)).foregroundStyle(OB.ink).frame(width: 130, alignment: .leading)
                        OBSegments(label: "Reply voice", options: [(SpeechSettings.Engine.system, "On this Mac"), (.openai, "OpenAI")],
                                   selection: Binding(get: { state.voiceEngine }, set: { e in
                                       state.voiceEngine = e
                                       state.voiceName = ""
                                   }))
                    }
                    HStack(spacing: 12) {
                        Button { state.playTestReply() } label: {
                            Label("Play a test reply", systemImage: "speaker.wave.2.fill").labelStyle(.titleAndIcon)
                        }
                        .buttonStyle(OBSecondaryButton())
                        .obControl("Play a test reply", hint: "Speaks one sample line in the chosen voice. No microphone needed.")
                        Text(voiceNote).font(.callout).foregroundStyle(OB.ink2).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }

    var voiceNote: String {
        if state.voiceEngine == .system { return "Spoken on this Mac. Nothing leaves it." }
        return state.keyIsSaved("OPENAI_API_KEY")
            ? "Each reply's text goes to OpenAI." : "Needs an OpenAI key. Until then it speaks on this Mac."
    }

    // MARK: - 6. Modes

    @ViewBuilder var modesStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 12) {
                OBChoiceCard(icon: "sparkles", title: "Background",
                             line: "Acts in your apps while you keep working. Your pointer stays put.",
                             footnote: "Default", selected: state.mode == .background) { state.mode = .background }
                OBChoiceCard(icon: "hand.point.up.left.fill", title: "Guide",
                             line: "Explains, points and draws. You do the clicking.",
                             footnote: "Never acts", selected: state.mode == .guide) { state.mode = .guide }
            }
            .fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 10) {
                OBSwitch(title: "Private mode", detail: "Shares one app you pick. Everything else is blacked out.",
                         isOn: Binding(get: { state.captureMode == .app }, set: { state.captureMode = $0 ? .app : .screen }),
                         hint: "Sends only one app's windows instead of the whole screen")
                if state.captureMode == .app { privateAppRow }
            }
            .padding(14)
            .background(RoundedRectangle(cornerRadius: 14).fill(OB.card))
            VStack(alignment: .leading, spacing: 10) {
                safetyRow(lead: HStack(spacing: 6) { OBKeycap(text: "esc"); OBKeycap(text: "esc") },
                          text: "Press Esc twice to stop everything, any time.",
                          spoken: "Press Escape twice to stop everything, any time.")
                safetyRow(lead: Image(systemName: "hand.raised.fill").font(.system(size: 20, weight: .semibold)).foregroundStyle(OB.ink),
                          text: state.confirmRisky
                            ? "It asks first only before sends, deletes, purchases, payments and passwords."
                            : "Asking first is off. Turn it on in Settings > Safety.")
            }
        }
    }

    func safetyRow<Lead: View>(lead: Lead, text: String, spoken: String? = nil) -> some View {
        HStack(spacing: 14) {
            lead.frame(width: 108).accessibilityHidden(true)
            Text(text).font(.system(.body, weight: .semibold)).foregroundStyle(OB.ink)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .accessibilityElement(children: .ignore)
        .obLabel(spoken ?? text)
    }

    // MARK: - 7. First try

    @ViewBuilder var firstTryStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                Button { runGuide() } label: {
                    Label(guide == .idle ? "Show me" : "Run again", systemImage: "play.fill").labelStyle(.titleAndIcon)
                }
                .buttonStyle(OBSecondaryButton())
                .disabled(guide.running)
                .obControl(guide == .idle ? "Show me" : "Run again",
                           hint: "OpenSkydive searches a practice directory in the picture above. Nothing on your Mac is touched.")
                Text(guide.caption).font(.system(.body, weight: .medium)).foregroundStyle(OB.ink2)
                    .obLabel("Practice: \(guide.caption)")
            }
            HStack(spacing: 10) {
                Button(hasKey ? "Or try a dry run on your own screen" : "Or try \u{201C}\(AppState.instantDemoText)\u{201D} on your screen") {
                    hasKey ? state.runDemo() : state.runInstantDemo()
                }
                .buttonStyle(OBTextButton(accent: true))
                .disabled(!flow.maySend(facts) || state.demo == .running)
                .obControl(hasKey ? "Try a dry run on your own screen" : "Try \(AppState.instantDemoText) on your screen",
                           hint: "Dry run: OpenSkydive looks and plans on your real screen, and clicks nothing. Uses the model you picked.")
                if let line = demoLine { Text(line).font(.callout).foregroundStyle(OB.ink2).lineLimit(2) }
            }
            VStack(spacing: 12) {
                OBSwitch(title: "Open OpenSkydive at login", detail: launchNote,
                         isOn: Binding(get: { launchAtLogin }, set: { on in
                             state.loginItem.set(on)
                             launchAtLogin = state.loginItem.isOn
                             launchNote = state.loginItem.note
                         }), hint: "Starts OpenSkydive when you log in")
                OBSwitch(title: "Remember my recent tasks", detail: "Kept on this Mac. A short summary goes with each request.",
                         isOn: $state.companion.memoryEnabled, hint: "Memory of your recent tasks and stated preferences")
            }
            .padding(14)
            .background(RoundedRectangle(cornerRadius: 14).fill(OB.card))
            openLine
            Label("You can change all of this in Settings.", systemImage: "gearshape.fill")
                .font(.system(.body, weight: .medium)).foregroundStyle(OB.ink2)
        }
    }

    /// How to open the command box later, also when the menu-bar icon hides behind the notch.
    /// Only a shortcut that works on this Mac is offered; a clash is said plainly.
    var openLine: some View {
        let open = state.workingOpenShortcut
        let fallback = "Open OpenSkydive any time from its menu-bar icon, or open the app again from Finder."
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                if let open { OBKeycap(text: open.display) }
                Text(open == nil ? fallback : "opens OpenSkydive from any app, even when its menu-bar icon is hidden.")
                    .font(.system(.body, weight: .semibold)).foregroundStyle(OB.ink)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let note = state.openShortcutNote {
                Label(note, systemImage: "exclamationmark.triangle.fill")
                    .font(.callout).foregroundStyle(OB.ink)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityElement(children: .ignore)
        .obLabel((open.map { "Press \($0.words) to open OpenSkydive from any app, even when its menu-bar icon is hidden." }
                  ?? fallback) + (state.openShortcutNote.map { " " + $0 } ?? ""))
    }

    var demoLine: String? {
        switch state.demo {
        case .idle: return nil
        case .running: return state.brainNote ?? "Planning on your screen"
        case .done(let n, _): return state.demoInstant ? "Ran instantly. Dry run, nothing moved." : "Planned \(n) step\(n == 1 ? "" : "s"). Nothing was clicked."
        case .failed(let why): return why
        }
    }

    func runGuide() {
        guideTask?.cancel()
        guideTask = Task { @MainActor in
            for phase in GuidePhase.script {
                withAnimation(reduceMotion ? nil : .spring(response: 0.6, dampingFraction: 0.8)) { guide = phase }
                AccessibilityNotification.Announcement(phase.caption).post()
                do { try await Task.sleep(for: .milliseconds(reduceMotion ? 700 : 1100)) } catch { return }
            }
            if state.voiceOn { state.playTestReply("Found one result: Jev Lindqvist.") }
        }
    }

    // MARK: - Hero art

    @ViewBuilder var hero: some View {
        ZStack {
            OB.sky(scheme)
            switch flow.step {
            case .welcome: EmptyView()
            case .model: ModelArt(selected: state.provider)
            case .share: ShareArt(recipients: state.shownRecipients, privateApp: state.captureMode == .app ? (state.sharedApp ?? "One app") : nil)
            case .permissions: PermissionsArt(granted: [axGranted, screenGranted, micGranted])
            case .voice: VoiceArt()
            case .modes: ModesArt()
            case .firstTry: PracticeStage(phase: guide)
            }
        }
    }
}

// MARK: - The practice run

/// The scripted first try: Background mode on a practice directory drawn in
/// the window. No model, no capture, no event is posted.
enum GuidePhase: Int, CaseIterable {
    case idle, asked, clickField, typing, pressSearch, done

    static let script: [GuidePhase] = [.asked, .clickField, .typing, .pressSearch, .done]

    var running: Bool { self != .idle && self != .done }

    var caption: String {
        switch self {
        case .idle: return "Watch it search a practice app."
        case .asked: return "You said: search the directory for Jev."
        case .clickField: return "Clicking the search field"
        case .typing: return "Typing Jev"
        case .pressSearch: return "Pressing Search"
        case .done: return "Done. Your pointer never moved."
        }
    }
}

// MARK: - Environment

private struct OnboardingStaticKey: EnvironmentKey { static let defaultValue = false }

extension EnvironmentValues {
    /// True while rendering onboarding to PNG: AppKit-backed controls are
    /// drawn as lookalikes, which ImageRenderer can draw.
    var onboardingStatic: Bool {
        get { self[OnboardingStaticKey.self] }
        set { self[OnboardingStaticKey.self] = newValue }
    }
}

/// A text field or menu drawn in SwiftUI (PNG renderer only).
struct OBFieldLook: View {
    let text: String
    var placeholder = false
    var mono = false
    var menu = false
    var body: some View {
        HStack {
            Text(text).font(mono ? .system(.body, design: .monospaced) : .body)
                .foregroundStyle(placeholder ? OB.ink2 : OB.ink).lineLimit(1)
            Spacer(minLength: 4)
            if menu { Image(systemName: "chevron.up.chevron.down").font(.system(size: 10, weight: .semibold)).foregroundStyle(OB.ink2) }
        }
        .padding(.horizontal, 8).frame(height: 26)
        .background(RoundedRectangle(cornerRadius: 6).fill(OB.surface))
        .overlay(RoundedRectangle(cornerRadius: 6).stroke(OB.line, lineWidth: 1))
    }
}
