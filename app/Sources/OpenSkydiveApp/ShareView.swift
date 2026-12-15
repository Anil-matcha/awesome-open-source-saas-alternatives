import OpenSkydiveClient
import OpenSkydiveCore
import SwiftUI

/// The one plain screen shown once before any frame is sent: what OpenSkydive
/// sends, and to whom, with a way to switch to Private mode.
struct ShareConsent: View {
    @ObservedObject var state: AppState
    var accepted: () -> Void
    @State var apps: [String] = []

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(state.disclosureText)
                .font(T.body).foregroundStyle(P.ink)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
                .padding(.bottom, state.disclosureNewLine == nil ? 10 : 4)
            if let new = state.disclosureNewLine {
                Text(new).font(T.callout.weight(.semibold)).foregroundStyle(P.ink).padding(.bottom, 10)
            }
            if state.captureMode == .app {
                HStack(spacing: 8) {
                    Text("App to share").font(T.callout).foregroundStyle(P.ink2)
                    Picker("", selection: $state.privateApp) {
                        Text("Pick an app").tag("")
                        ForEach(apps, id: \.self) { Text($0).tag($0) }
                    }
                    .labelsHidden().frame(width: 200)
                    .accessibilityLabel("App to share in Private mode")
                }
                .padding(.bottom, 6)
                Text(state.sendingText).font(T.callout).foregroundStyle(P.ink2).padding(.bottom, 12)
            } else {
                Text(Disclosure.privateModeHint).font(T.callout).foregroundStyle(P.ink2).padding(.bottom, 12)
            }
            HStack(spacing: 10) {
                Button("I understand") {
                    state.acceptDisclosure()
                    accepted()
                }
                .buttonStyle(PrimaryButton())
                .disabled(state.captureMode == .app && state.sharedApp == nil)
                Button(state.captureMode == .screen ? "Use Private mode instead" : "Share the whole screen") {
                    state.captureMode = state.captureMode == .screen ? .app : .screen
                }
                .buttonStyle(LinkButton())
            }
        }
        .onAppear { apps = SettingsView.appChoices(state.privateApp) }
    }
}

/// Standalone window for installs that finished onboarding before the
/// disclosure existed, or skipped it: shown before the first connection.
struct DisclosureView: View {
    @ObservedObject var state: AppState
    var done: () -> Void = {}

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                DropMark(size: 28)
                Text("Before OpenSkydive starts").font(T.title).foregroundStyle(P.ink)
            }
            .padding(.bottom, 14)
            ShareConsent(state: state, accepted: done)
            Spacer(minLength: 0)
        }
        .padding(28)
        .frame(width: 480, height: 250, alignment: .topLeading)
        .background(P.surface)
    }
}
