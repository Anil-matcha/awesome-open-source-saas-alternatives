import Foundation
import Testing
@testable import OpenSkydiveCore

/// A UserDefaults that keeps everything in a dictionary. Every accessor the
/// code under test uses is overridden, so no preferences file is touched.
final class MemoryDefaults: UserDefaults {
    private var values: [String: Any] = [:]
    init() { super.init(suiteName: "openskydive.tests.memory")! }
    override func object(forKey key: String) -> Any? { values[key] }
    override func set(_ value: Any?, forKey key: String) { values[key] = value }
    override func set(_ value: Bool, forKey key: String) { values[key] = value }
    override func removeObject(forKey key: String) { values[key] = nil }
    override func data(forKey key: String) -> Data? { values[key] as? Data }
    override func bool(forKey key: String) -> Bool { values[key] as? Bool ?? false }
    override func string(forKey key: String) -> String? { values[key] as? String }
}

/// Regression: on a Mac with several keyboard layouts, macOS switches the
/// input source on ⌃Space, so holding OpenSkydive's default talk shortcut changed
/// the layout instead of talking.
@Suite struct SystemShortcutsTests {
    let controlSpace = Shortcut(keyCode: 49, modifiers: [.control])
    let layouts: [[String: Any]] = [
        ["InputSourceKind": "Keyboard Layout", "KeyboardLayout Name": "U.S."],
        ["InputSourceKind": "Keyboard Layout", "KeyboardLayout Name": "Arabic"],
        ["InputSourceKind": "Non Keyboard Input Method", "Bundle ID": "com.apple.CharacterPaletteIM"],
    ]

    func hotKey(enabled: Bool, key: Int, flags: Int) -> [String: Any] {
        ["enabled": enabled, "value": ["parameters": [32, key, flags], "type": "standard"]]
    }

    @Test func readsTheInputSourceShortcutsMacOSHolds() {
        let table: [String: Any] = ["60": hotKey(enabled: true, key: 49, flags: 262_144),
                                    "61": hotKey(enabled: true, key: 49, flags: 786_432)]
        #expect(SystemShortcuts.inputSourceShortcuts(symbolicHotKeys: table)
            == [controlSpace, Shortcut(keyCode: 49, modifiers: [.control, .option])])
    }

    @Test func aMacThatNeverChangedThemHasTheMacOSDefaults() {
        #expect(SystemShortcuts.inputSourceShortcuts(symbolicHotKeys: nil).contains(controlSpace))
        #expect(SystemShortcuts.inputSourceShortcuts(symbolicHotKeys: [:]).contains(controlSpace))
    }

    @Test func aDisabledOrMovedShortcutIsNotHeld() {
        let off: [String: Any] = ["60": hotKey(enabled: false, key: 49, flags: 262_144)]
        #expect(!SystemShortcuts.holds(controlSpace, symbolicHotKeys: off, keyboardSources: 3))
        let moved: [String: Any] = ["60": hotKey(enabled: true, key: 49, flags: 1_048_576)]
        #expect(!SystemShortcuts.holds(controlSpace, symbolicHotKeys: moved, keyboardSources: 3))
    }

    @Test func onlyKeyboardsCountAsInputSources() {
        #expect(SystemShortcuts.keyboardSources(layouts) == 2)
        #expect(SystemShortcuts.keyboardSources(nil) == 0)
    }

    @Test func oneKeyboardKeepsControlSpace() {
        #expect(SystemShortcuts.defaultTalk(symbolicHotKeys: nil, keyboardSources: 1) == Shortcut.defaultTalk)
        #expect(!SystemShortcuts.holds(controlSpace, symbolicHotKeys: nil, keyboardSources: 1))
    }

    /// Settings kept in memory: nothing is read from or written to ~/Library/Preferences.
    func withSuite(_ body: (UserDefaults) -> Void) {
        body(MemoryDefaults())
    }

    @Test func aSavedControlSpaceMovesOnceAndSaysSo() {
        withSuite { d in
            var old = CompanionSettings()
            old.talk = controlSpace
            old.memoryEnabled = false
            old.save(to: d)

            let first = CompanionSettings.load(from: d, symbolicHotKeys: nil, keyboardSources: 5)
            #expect(first.moved)
            #expect(first.settings.talk == SystemShortcuts.fallbackTalk)
            #expect(first.settings.memoryEnabled == false)  // the rest of the settings are kept
            #expect(CompanionSettings.load(from: d).talk == SystemShortcuts.fallbackTalk)  // saved
            #expect(SystemShortcuts.movedNote().contains("⌃⇧Space"))

            // The next launch says nothing, and choosing ⌃Space on purpose is kept.
            #expect(!CompanionSettings.load(from: d, symbolicHotKeys: nil, keyboardSources: 5).moved)
            old.save(to: d)
            let again = CompanionSettings.load(from: d, symbolicHotKeys: nil, keyboardSources: 5)
            #expect(again.settings.talk == controlSpace)
            #expect(!again.moved)
        }
    }

    @Test func aSavedControlSpaceStaysWhereMacOSDoesNotHoldIt() {
        withSuite { d in
            var old = CompanionSettings()
            old.talk = controlSpace
            old.save(to: d)
            let one = CompanionSettings.load(from: d, symbolicHotKeys: nil, keyboardSources: 1)
            #expect(one.settings.talk == controlSpace)
            #expect(!one.moved)
            #expect(!d.bool(forKey: CompanionSettings.talkMovedKey))
        }
    }

    @Test func neverSavedGetsTheNewDefaultWithoutANotice() {
        withSuite { d in
            let fresh = CompanionSettings.load(from: d, symbolicHotKeys: nil, keyboardSources: 2)
            #expect(fresh.settings.talk == SystemShortcuts.fallbackTalk)
            #expect(!fresh.moved)
            #expect(d.data(forKey: CompanionSettings.defaultsKey) == nil)  // still the default, not a saved choice
        }
    }

    @Test func aSavedOtherShortcutIsLeftAlone() {
        withSuite { d in
            var mine = CompanionSettings()
            mine.talk = Shortcut(keyCode: 40, modifiers: [.option, .cmd])
            mine.save(to: d)
            let got = CompanionSettings.load(from: d, symbolicHotKeys: nil, keyboardSources: 5)
            #expect(got.settings.talk == mine.talk)
            #expect(!got.moved)
        }
    }

    @Test func keyAnswersAreRememberedBrieflyAndClearedOnSave() {
        var calls = 0
        var clock = Date(timeIntervalSince1970: 1000)
        var saved = false
        let cache = KeyPresence(ttl: 5, now: { clock }, lookup: { _ in calls += 1; return saved })
        #expect(!cache.has("OPENAI_API_KEY"))
        #expect(!cache.has("OPENAI_API_KEY"))
        #expect(calls == 1)
        saved = true
        #expect(!cache.has("OPENAI_API_KEY"))  // still the remembered answer
        cache.clear()
        #expect(cache.has("OPENAI_API_KEY"))
        #expect(calls == 2)
        clock = clock.addingTimeInterval(6)
        #expect(cache.has("OPENAI_API_KEY"))
        #expect(calls == 3)
    }

    @Test func severalKeyboardsMoveTheDefaultTalkShortcut() {
        let talk = SystemShortcuts.defaultTalk(symbolicHotKeys: nil, keyboardSources: 2)
        #expect(talk == SystemShortcuts.fallbackTalk)
        #expect(talk.display == "⌃⇧Space")
        #expect(ShortcutRules.allowed(talk))
        #expect(ShortcutRules.conflict(talk) == nil)
        #expect(!SystemShortcuts.holds(talk, symbolicHotKeys: nil, keyboardSources: 2))
        #expect(SystemShortcuts.note(controlSpace).contains("switches the keyboard input source"))
    }
}
