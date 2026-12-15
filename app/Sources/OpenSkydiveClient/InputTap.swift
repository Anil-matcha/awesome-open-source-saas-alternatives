import CoreGraphics
import Foundation
import OpenSkydiveCore

/// Listen-only CGEventTap: tells the session when the user touches the mouse
/// or keyboard (stop, NACK) and when Esc is pressed twice (stop everything).
/// It never modifies or blocks events. Events OpenSkydive posts carry
/// `OpenSkydive.eventTag` and are ignored.
public final class UserInputTap {
    public var onDecision: ((InputArbiter.Decision, ObservedInput) -> Void)?
    /// Every Esc the user presses (not ours): stops speech and clears ink.
    public var onEscape: (() -> Void)?
    /// Whether commands are in flight (user input interrupts only then).
    public var agentBusy: () -> Bool = { false }
    public private(set) var arbiter = InputArbiter()
    public private(set) var error: String?
    let clock: SessionClock
    var tap: CFMachPort?
    var source: CFRunLoopSource?

    public init(clock: SessionClock) { self.clock = clock }

    public static let mask: CGEventMask = {
        let types: [CGEventType] = [.keyDown, .keyUp, .flagsChanged, .leftMouseDown, .rightMouseDown, .otherMouseDown,
                                    .leftMouseUp, .mouseMoved, .leftMouseDragged, .rightMouseDragged, .scrollWheel]
        return types.reduce(CGEventMask(0)) { $0 | (CGEventMask(1) << $1.rawValue) }
    }()

    /// Reduce a CGEvent to what the arbiter needs. Pure; tests feed synthetic events.
    public static func observe(_ type: CGEventType, _ event: CGEvent, time: Double) -> ObservedInput? {
        let kind: ObservedInput.Kind
        switch type {
        case .keyDown: kind = .keyDown
        case .keyUp: kind = .keyUp
        case .flagsChanged: kind = .flagsChanged
        case .leftMouseDown, .rightMouseDown, .otherMouseDown: kind = .mouseDown
        case .leftMouseUp, .rightMouseUp, .otherMouseUp: kind = .mouseUp
        case .mouseMoved: kind = .mouseMove
        case .leftMouseDragged, .rightMouseDragged, .otherMouseDragged: kind = .mouseDrag
        case .scrollWheel: kind = .scroll
        default: return nil
        }
        let isKey = kind == .keyDown || kind == .keyUp || kind == .flagsChanged
        let code = (kind == .keyDown || kind == .keyUp) ? UInt16(event.getIntegerValueField(.keyboardEventKeycode)) : nil
        let p = isKey ? nil : Optional(event.location)
        return ObservedInput(kind: kind, keyCode: code, userData: event.getIntegerValueField(.eventSourceUserData), time: time,
                             x: p.map { Double($0.x) }, y: p.map { Double($0.y) })
    }

    /// How much pointer motion counts as the user taking over.
    public var tolerance: PointerTolerance = .standard {
        didSet { arbiter.apply(tolerance) }
    }

    /// Feed one event through the arbiter (also used by tests).
    @discardableResult
    public func handle(_ input: ObservedInput) -> InputArbiter.Decision {
        if input.kind == .keyDown, input.keyCode == 53, !input.isOurs { onEscape?() }
        let d = arbiter.observe(input, agentBusy: agentBusy())
        if d != .ignore { onDecision?(d, input) }
        return d
    }

    public func resetKillSwitch() { arbiter.killSwitch.reset() }

    /// Install on the main run loop. Needs Accessibility or Input Monitoring;
    /// returns false (and sets `error`) when the system refuses.
    @discardableResult
    public func start() -> Bool {
        let ref = Unmanaged.passUnretained(self).toOpaque()
        let cb: CGEventTapCallBack = { _, type, event, refcon in
            guard let refcon else { return Unmanaged.passUnretained(event) }
            let me = Unmanaged<UserInputTap>.fromOpaque(refcon).takeUnretainedValue()
            if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
                if let t = me.tap { CGEvent.tapEnable(tap: t, enable: true) }
            } else if let o = UserInputTap.observe(type, event, time: me.clock.now()) {
                me.handle(o)
            }
            return Unmanaged.passUnretained(event)
        }
        guard let t = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly,
                                        eventsOfInterest: Self.mask, callback: cb, userInfo: ref)
        else {
            error = "cannot create the input tap (grant Accessibility or Input Monitoring)"
            return false
        }
        tap = t
        source = CFMachPortCreateRunLoopSource(nil, t, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
        CGEvent.tapEnable(tap: t, enable: true)
        return true
    }

    public func stop() {
        if let t = tap { CGEvent.tapEnable(tap: t, enable: false) }
        if let s = source { CFRunLoopRemoveSource(CFRunLoopGetMain(), s, .commonModes) }
        tap = nil
        source = nil
    }
}
