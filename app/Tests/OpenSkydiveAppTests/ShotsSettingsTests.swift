import Foundation
import Testing
@testable import OpenSkydiveApp

/// Settings kept in memory, so the test touches no file in ~/Library/Preferences.
private final class MemoryDefaults: UserDefaults {
    private var values: [String: Any] = [:]
    init() { super.init(suiteName: "openskydive.tests.memory")! }
    override func object(forKey key: String) -> Any? { values[key] }
    override func set(_ value: Any?, forKey key: String) { values[key] = value }
    override func string(forKey key: String) -> String? { values[key] as? String }
}

/// Regression: `--shot onboarding-try` set the Demo model in the user's own
/// settings, so the real install kept planning without ever acting.
@Test func shotsNeverWriteTheUsersSettings() {
    let before = (AppState.store, HistoryStore.enabled)
    defer { (AppState.store, HistoryStore.enabled) = before }
    let marker = "shots-isolation-\(UUID().uuidString)"

    // A shot's own store is a named throwaway suite, never the standard settings.
    #expect(Shots.suite == "ai.openskydive.app.shots")
    #expect(Shots.suite != Bundle.main.bundleIdentifier)

    Shots.isolateSettings(store: MemoryDefaults())
    #expect(AppState.store !== UserDefaults.standard)
    #expect(HistoryStore.enabled == false)

    // What a shot sets (provider Demo) lands in that store only.
    AppState.store.set("Demo", forKey: marker)
    #expect(AppState.store.string(forKey: marker) == "Demo")
    #expect(UserDefaults.standard.object(forKey: marker) == nil)
}
