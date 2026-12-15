import CoreGraphics
import Foundation
import Testing
@testable import OpenSkydiveCore

// A 14-inch MacBook Pro screen (points): the notch spans x 680...832 at the top.
private let screen = CGRect(x: 0, y: 0, width: 1512, height: 982)
private let left = CGRect(x: 0, y: 950, width: 680, height: 32)
private let right = CGRect(x: 832, y: 950, width: 680, height: 32)

@Test func notchIsTheStripBetweenTheTwoTopAreas() {
    #expect(CommandBox.notch(leftArea: left, rightArea: right) == CGRect(x: 680, y: 950, width: 152, height: 32))
    #expect(CommandBox.notch(leftArea: nil, rightArea: nil) == nil)  // no notch
    #expect(CommandBox.notch(leftArea: .zero, rightArea: .zero) == nil)
    #expect(CommandBox.notch(leftArea: right, rightArea: left) == nil)
}

@Test func commandBoxFloatsWhenTheIconIsHiddenOrUnderTheNotch() {
    let notch = CommandBox.notch(leftArea: left, rightArea: right)
    let clear = CGRect(x: 1200, y: 952, width: 24, height: 24)
    let underNotch = CGRect(x: 760, y: 952, width: 24, height: 24)
    #expect(CommandBox.presentation(button: clear, visible: true, screen: screen, notch: notch) == .popover)
    #expect(CommandBox.presentation(button: underNotch, visible: true, screen: screen, notch: notch) == .floating)
    #expect(CommandBox.presentation(button: clear, visible: false, screen: screen, notch: notch) == .floating)  // occluded
    #expect(CommandBox.presentation(button: nil, visible: true, screen: screen, notch: notch) == .floating)
    #expect(CommandBox.presentation(button: .zero, visible: true, screen: screen, notch: notch) == .floating)
    // Pushed off the screen (macOS drops items that do not fit).
    #expect(CommandBox.presentation(button: CGRect(x: -40, y: 952, width: 24, height: 24), visible: true,
                                    screen: screen, notch: notch) == .floating)
    // No notch: the icon anywhere in the bar holds the popover.
    #expect(CommandBox.presentation(button: underNotch, visible: true, screen: screen, notch: nil) == .popover)
}

@Test func floatingBoxSitsCentredUnderTheMenuBar() {
    let visible = CGRect(x: 0, y: 0, width: 1512, height: 950)
    let o = CommandBox.floatingOrigin(size: CGSize(width: 340, height: 420), visibleFrame: visible)
    #expect(o == CGPoint(x: 586, y: 518))
}

@Test func openShortcutDefaultsToShiftCommandSpaceAndKeepsAnExplicitNone() throws {
    #expect(CompanionSettings().open == Shortcut.defaultOpen)
    #expect(Shortcut.defaultOpen.display == "⇧⌘Space")
    #expect(ShortcutRules.conflict(Shortcut.defaultOpen) == nil)
    // Never the talk shortcut on any Mac: ⌃Space, or ⌃⇧Space where macOS holds ⌃Space.
    #expect(Shortcut.defaultOpen != Shortcut.defaultTalk)
    #expect(Shortcut.defaultOpen != Shortcut(keyCode: 49, modifiers: [.control, .shift]))
    // Not a VoiceOver command (⌃⌥ is the VoiceOver modifier) or an input-source default (⌃Space, ⌃⌥Space).
    #expect(!Shortcut.defaultOpen.modifiers.isSuperset(of: [.control, .option]))
    #expect(ShortcutRules.allowed(Shortcut.defaultOpen, others: [Shortcut.defaultTalk]))
    // Settings saved before the shortcut existed get it.
    let old = try JSONDecoder().decode(CompanionSettings.self, from: Data(#"{"memoryEnabled":true}"#.utf8))
    #expect(old.open == Shortcut.defaultOpen)
    // Turned off stays off across a save and load.
    var off = CompanionSettings()
    off.open = nil
    let back = try JSONDecoder().decode(CompanionSettings.self, from: JSONEncoder().encode(off))
    #expect(back.open == nil)
    // A saved open shortcut equal to talk is dropped, talk wins.
    var clash = CompanionSettings()
    clash.talk = Shortcut.defaultOpen
    let loaded = try JSONDecoder().decode(CompanionSettings.self, from: JSONEncoder().encode(clash))
    #expect(loaded.talk == Shortcut.defaultOpen)
    #expect(loaded.open == nil)
}

@Test func defaultOpenShortcutIsFreeOnAMacWithFiveKeyboardLayouts() {
    // macOS input-source shortcuts (60, 61) never hold it, and it is never
    // the talk shortcut, whichever default talk this Mac gets.
    for sources in [1, 2, 5] {
        #expect(!SystemShortcuts.holds(Shortcut.defaultOpen, symbolicHotKeys: nil, keyboardSources: sources))
        let talk = SystemShortcuts.defaultTalk(symbolicHotKeys: nil, keyboardSources: sources)
        #expect(talk != Shortcut.defaultOpen)
        #expect(CommandBox.openShortcutProblem(open: Shortcut.defaultOpen, talk: talk, stop: nil, systemHeld: false) == nil)
    }
    #expect(Shortcut.defaultOpen != SystemShortcuts.fallbackTalk)
}

@Test func openShortcutClashesAreSaidPlainly() {
    let open = Shortcut.defaultOpen
    let talk = Shortcut.defaultTalk
    #expect(CommandBox.openShortcutProblem(open: open, talk: talk, stop: nil, systemHeld: false) == nil)
    #expect(CommandBox.openShortcutProblem(open: nil, talk: talk, stop: nil, systemHeld: true) == nil)
    #expect(CommandBox.openShortcutProblem(open: open, talk: open, stop: nil, systemHeld: false)?
        .contains("is your talk shortcut") == true)
    #expect(CommandBox.openShortcutProblem(open: open, talk: talk, stop: open, systemHeld: false)?
        .contains("is your stop shortcut") == true)
    #expect(CommandBox.openShortcutProblem(open: open, talk: talk, stop: nil, systemHeld: true)?
        .contains("switches the keyboard input source") == true)
    #expect(CommandBox.openShortcutProblem(open: open, talk: talk, stop: nil, systemHeld: false, registered: false)?
        .contains("already used by another app") == true)
    // Every note says where to fix it.
    #expect(CommandBox.openShortcutProblem(open: open, talk: open, stop: nil, systemHeld: false)?
        .contains("Settings > Shortcuts") == true)
}

@Test func everyOpenSkydiveShortcutNeedsItsOwnKeys() {
    let c = ShortcutRules.conflict(Shortcut.defaultTalk, others: [Shortcut.defaultTalk])
    #expect(c?.blocking == true)
    #expect(c?.message.contains("already a OpenSkydive shortcut") == true)
    #expect(!ShortcutRules.allowed(Shortcut(keyCode: 53, modifiers: [.control]), others: []))  // Esc
    #expect(!ShortcutRules.allowed(Shortcut("cmd+space")!, others: []))  // Spotlight
}
