import Foundation
import OpenSkydiveCore
import Testing
@testable import OpenSkydiveApp

/// A default install makes no update request: the daily check is off until
/// turned on, and with it off the daily tick never starts a check.
@MainActor
@Test func dailyUpdateCheckIsOffByDefaultAndTickDoesNothing() {
    let suite = "ai.openskydive.app.update-default-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    #expect(!state.updateDaily)
    let u = UpdateController(state: state, appURL: URL(fileURLWithPath: "/nonexistent/OpenSkydive.app"), current: "0.2.0")
    u.dailyTick()
    #expect(u.phase == .idle)
    #expect(store.object(forKey: "updateLastCheck") == nil)  // nothing was asked

    state.updateDaily = true
    #expect(store.bool(forKey: "updateDailyCheck"))
    #expect(AppState(store: store).updateDaily)
    // Checked within the last day: the tick still waits.
    store.set(Date(), forKey: "updateLastCheck")
    u.dailyTick()
    #expect(u.phase == .idle)
}

@MainActor
@Test func updateMenuFollowsThePhase() {
    let suite = "ai.openskydive.app.update-menu-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let u = UpdateController(state: AppState(store: store), appURL: URL(fileURLWithPath: "/nonexistent/OpenSkydive.app"),
                             current: "0.2.0")
    #expect(u.menuTitle == "Check for Updates…" && u.menuEnabled)
}
