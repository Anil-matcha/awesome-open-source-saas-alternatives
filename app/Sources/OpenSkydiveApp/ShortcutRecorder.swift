import AppKit
import OpenSkydiveCore
import SwiftUI

/// Shows a shortcut and records a new one: press Change, then the keys.
/// Esc cancels. A shortcut macOS already uses is refused with the reason;
/// a soft conflict (input source switching) is kept with a warning.
struct ShortcutRecorder: View {
    var current: Shortcut?
    /// The other OpenSkydive shortcuts: a new one must differ from each.
    var others: [Shortcut?]
    var clearable: Bool
    var onSet: (Shortcut?) -> Void

    @State private var recording = false
    @State private var monitor: Any?
    @State private var problem: ShortcutRules.Conflict?

    var body: some View {
        VStack(alignment: .trailing, spacing: 4) {
            HStack(spacing: 6) {
                Keycap(text: recording ? "Press keys" : current?.display ?? "None")
                Button(recording ? "Cancel" : "Change") { recording ? stop() : start() }
                if clearable, current != nil, !recording {
                    Button("Remove") {
                        problem = nil
                        onSet(nil)
                    }
                }
            }
            if let p = problem ?? current.flatMap({ ShortcutRules.conflict($0, others: others.compactMap { $0 }) }) {
                Text(p.message).font(T.caption).foregroundStyle(p.blocking ? P.cutaway : P.hold)
                    .multilineTextAlignment(.trailing).frame(maxWidth: 280, alignment: .trailing)
            }
        }
        .onDisappear { stop() }
    }

    func start() {
        problem = nil
        recording = true
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { e in
            let s = Shortcut(keyCode: e.keyCode, modifiers: Shortcut.modifiers(fromFlags: UInt64(e.modifierFlags.rawValue)))
            if s.keyCode == Shortcut.escapeKeyCode && s.modifiers.isEmpty {
                stop()
                return nil
            }
            let c = ShortcutRules.conflict(s, others: others.compactMap { $0 })
            problem = c
            if !(c?.blocking ?? false) { onSet(s) }
            stop()
            return nil  // the recorded keys go nowhere else
        }
    }

    func stop() {
        recording = false
        if let m = monitor { NSEvent.removeMonitor(m) }
        monitor = nil
    }
}
