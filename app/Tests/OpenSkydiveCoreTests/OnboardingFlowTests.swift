import Testing
@testable import OpenSkydiveCore

private let noConsent = OnboardingFlow.Facts(consentCovered: false)
private let consent = OnboardingFlow.Facts(consentCovered: true)

/// One move, and whether it was allowed (#expect cannot call a mutating method).
private enum Move { case next, back, skip }

private func apply(_ f: inout OnboardingFlow, _ m: Move, _ facts: OnboardingFlow.Facts) -> Bool {
    switch m {
    case .next: return f.next(facts)
    case .back: return f.back()
    case .skip: return f.skip(facts)
    }
}

@Test func onboardingOrderMatchesTheSevenScreens() {
    #expect(OnboardingStep.allCases == [.welcome, .model, .share, .permissions, .voice, .modes, .firstTry])
    #expect(OnboardingStep.allCases.filter(\.isGate) == [.share, .permissions])
    #expect(OnboardingFlow(step: .share).position == "Step 3 of 7")
}

@Test func continueStopsAtTheDisclosureUntilConsent() {
    var f = OnboardingFlow()
    #expect(apply(&f, .next, noConsent) && f.step == .model)
    #expect(apply(&f, .next, noConsent) && f.step == .share)
    // However many times: no consent, no way forward.
    for _ in 0..<5 {
        let moved = apply(&f, .next, noConsent)
        #expect(!moved)
    }
    #expect(f.step == .share)
    #expect(!f.maySend(noConsent))
    #expect(apply(&f, .next, consent) && f.step == .permissions)
}

@Test func nothingCanBeSentBeforeConsentFromAnyPathOrStep() {
    // Every reachable state, by every move, without consent: sending stays
    // refused, nothing after the disclosure is entered, nothing finishes.
    var frontier = [OnboardingFlow()]
    var visited: [OnboardingFlow] = []
    let moves: [Move] = [.next, .back, .skip]
    while let f = frontier.popLast() {
        if visited.contains(f) { continue }
        visited.append(f)
        #expect(!f.maySend(noConsent))
        #expect(f.step <= .share)
        #expect(!f.finished)
        for m in moves {
            var g = f
            if apply(&g, m, noConsent) { frontier.append(g) }
        }
    }
    #expect(visited.contains { $0.step == .share })
}

@Test func skipNeverSkipsConsentOrThePermissionCheck() {
    var model = OnboardingFlow(step: .model)
    #expect(model.skipTarget(noConsent) == .share)
    #expect(apply(&model, .skip, noConsent) && model.step == .share)
    // The gates and the welcome offer no Skip.
    #expect(!OnboardingFlow(step: .welcome).canSkip)
    #expect(!OnboardingFlow(step: .share).canSkip)
    #expect(!OnboardingFlow(step: .permissions).canSkip)
    var share = OnboardingFlow(step: .share)
    #expect(!apply(&share, .skip, consent) && share.step == .share)
    // Past the disclosure, Skip never jumps over permissions.
    var f = OnboardingFlow()
    #expect(apply(&f, .next, noConsent))
    #expect(apply(&f, .skip, noConsent) && f.step == .share)
    #expect(apply(&f, .next, consent) && f.step == .permissions)
    #expect(!apply(&f, .skip, consent) && f.step == .permissions)
    #expect(apply(&f, .next, consent) && f.step == .voice)
    #expect(apply(&f, .skip, consent) && f.step == .firstTry)
    #expect(f.seen.isSuperset(of: [.share, .permissions]))
    // The last step has Done, not Skip.
    #expect(!f.canSkip)
    #expect(!apply(&f, .skip, consent) && !f.finished)
    // Consent withdrawn by a model change on the way: Skip from voice is refused.
    var voice = OnboardingFlow.walked(to: .voice)
    #expect(!apply(&voice, .skip, noConsent) && voice.step == .voice)
}

@Test func walkedFlowPassesEveryGate() {
    let f = OnboardingFlow.walked(to: .firstTry)
    #expect(f.step == .firstTry)
    #expect(f.seen == Set(OnboardingStep.allCases))
    #expect(f.canFinish(consent))
}

@Test func finishingNeedsConsentAndThePermissionsPage() {
    // Opened straight at the last step (screenshots), it cannot finish: no gate was shown.
    var direct = OnboardingFlow(step: .firstTry)
    #expect(!direct.canFinish(consent))
    #expect(!apply(&direct, .next, consent))
    #expect(!apply(&direct, .skip, consent))
    #expect(!direct.finished)

    var f = OnboardingFlow()
    while f.step != .firstTry { #expect(apply(&f, .next, consent)) }
    #expect(f.canFinish(consent))
    #expect(!f.canFinish(noConsent))  // the model changed to a new company: ask again first
    #expect(!apply(&f, .next, noConsent))
    #expect(apply(&f, .next, consent) && f.finished)
    #expect(!apply(&f, .back, consent))
}

@Test func changingTheModelAfterConsentBlocksSendingUntilAskedAgain() {
    var f = OnboardingFlow()
    while f.step != .firstTry { #expect(apply(&f, .next, consent)) }
    #expect(f.maySend(consent))
    // Back to the model, pick a company not accepted yet.
    while f.step != .model { #expect(apply(&f, .back, consent)) }
    #expect(f.canEnter(.firstTry, consent))
    #expect(!f.canEnter(.firstTry, noConsent))
    #expect(!f.canEnter(.voice, noConsent))
    #expect(apply(&f, .skip, noConsent) && f.step == .share)
    #expect(!apply(&f, .next, noConsent))
    #expect(!f.maySend(noConsent))
    #expect(apply(&f, .next, consent))
    #expect(f.step == .permissions)
    #expect(!apply(&f, .skip, consent))  // permissions: no Skip
    while f.step != .firstTry { #expect(apply(&f, .next, consent)) }
    #expect(f.maySend(consent))
}

@Test func backGoesToEveryEarlierStep() {
    var f = OnboardingFlow()
    #expect(!f.canGoBack)
    #expect(!apply(&f, .back, consent))
    for _ in 0..<3 { #expect(apply(&f, .next, consent)) }
    #expect(f.step == .permissions)
    #expect(apply(&f, .back, consent) && f.step == .share)
    #expect(apply(&f, .back, consent) && f.step == .model)
    #expect(apply(&f, .back, consent) && f.step == .welcome)
    #expect(!f.canSkip)
}
