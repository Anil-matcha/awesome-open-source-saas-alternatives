import Foundation
import Testing
@testable import OpenSkydiveCore

@Suite struct ElementTableTests {
    func cmd(_ s: String) -> Command? { CommandParser.parse(s)?.command }
    func rejected(_ s: String) -> String? {
        if case .rejected(let r)? = CommandParser.parse(s)?.result { return r }
        return nil
    }

    @Test func elementLinesParseLikeThePythonGrammar() {
        #expect(cmd("press #12") == .pressElement(n: 12))
        #expect(cmd("click #3") == .pressElement(n: 3))
        #expect(cmd(#"type #7 "Jev""#) == .typeElement(n: 7, text: "Jev"))
        // The brain's canonical quoting (Python `quote`) round-trips.
        #expect(cmd(#"type #7 "a \"b\"\n""#) == .typeElement(n: 7, text: "a \"b\"\n"))
        #expect(cmd("focus #1") == .focusElement(n: 1))
        #expect(cmd("press #12")?.element == 12 && cmd("press return")?.element == nil)
        #expect(cmd("press #2")?.isMutating == true && cmd("focus #2")?.isMutating == true)
        #expect(cmd("press #2")?.point == nil)  // no coordinates: never planned as pointer events
        #expect(rejected("press #2 left") != nil)
        #expect(rejected("rightclick #2") != nil)
        #expect(rejected("type #1 Jev") != nil)
        #expect(rejected("focus 3") != nil)
        #expect(rejected("press #0") != nil)
        #expect(CommandParser.parse("Focus on the field") == nil)  // prose
        #expect(cmd(##"type "#1 hi""##) == .type(text: "#1 hi"))  // plain typing is unchanged
    }

    @Test func elementCommandsPlanNoOSEvents() throws {
        var held = HeldState()
        for c in [Command.pressElement(n: 1), .typeElement(n: 1, text: "x"), .focusElement(n: 1)] {
            #expect(try EventPlanner.plan(c, mapping: nil, held: &held).isEmpty)
        }
    }

    func snap(_ role: String = "AXButton", name: String = "Send", f: [Double] = [10, 20, 60, 24], enabled: Bool = true, pid: Int32 = 42)
        -> ElementSnapshot
    {
        ElementSnapshot(role: role, name: name, frame: f, enabled: enabled, pid: pid)
    }

    @Test func staleCheckComparesRoleNameAndFrame() {
        let then = snap()
        #expect(ElementCheck.changed(then, snap()) == nil)
        #expect(ElementCheck.changed(then, snap(f: [10.6, 20, 60, 24.4])) == nil)  // rounding
        #expect(ElementCheck.changed(then, snap(enabled: false)) == nil)  // reported separately
        #expect(ElementCheck.changed(then, nil) == "element gone")
        #expect(ElementCheck.changed(then, snap("AXStaticText")) == "role changed")
        #expect(ElementCheck.changed(then, snap(name: "Delete")) == "label changed")
        #expect(ElementCheck.changed(then, snap(f: [10, 60, 60, 24])) == "frame changed")
        #expect(ElementCheck.changed(then, snap(pid: 7)) == "element in another process")
    }

    func entry(_ role: String, _ x: Int, _ y: Int, actionable: Bool, enabled: Bool = true, ref: Int) -> ElementEntry<Int> {
        ElementEntry(info: AXElementInfo(role: role, title: "t\(ref)", x: x, y: y, w: 10, h: 10), actionable: actionable,
                     snapshot: snap(role, name: "t\(ref)", enabled: enabled), ref: ref)
    }

    @Test func tableListsActionableFirstInReadingOrderAndCaps() {
        let items = [
            entry("AXStaticText", 0, 0, actionable: false, ref: 1),
            entry("AXButton", 50, 100, actionable: true, ref: 2),
            entry("AXButton", 10, 100, actionable: true, ref: 3),
            entry("AXButton", 0, 0, actionable: true, enabled: false, ref: 4),
            entry("AXTextField", 0, 40, actionable: true, ref: 5),
        ]
        let (all, cut) = ElementOrdering.numbered(items)
        #expect(all.map(\.ref) == [5, 3, 2, 4, 1] && !cut)
        #expect(all.map { $0.info.n } == [1, 2, 3, 4, 5])
        #expect(all[3].info.enabled == false && all[0].info.enabled == nil)
        let (few, cut2) = ElementOrdering.numbered(items, limit: 2)
        #expect(few.map(\.ref) == [5, 3] && cut2)
        #expect(ElementOrdering.sameTable(all, ElementOrdering.numbered(items).0))
        #expect(!ElementOrdering.sameTable(all, few))
    }

    @Test func storeKeepsTheLastTables() {
        var s = ElementTableStore<Int>(capacity: 2)
        let (t, _) = ElementOrdering.numbered([entry("AXButton", 0, 0, actionable: true, ref: 9)])
        let a = s.add(t), b = s.add(t), c = s.add(t)
        #expect(Set([a, b, c]).count == 3 && s.latest == c)
        #expect(s.lookup(table: a, n: 1) == nil)  // evicted
        #expect(s.lookup(table: c, n: 1)?.ref == 9 && s.lookup(table: c, n: 2) == nil)
    }

    @Test func wireShapes() throws {
        let w = try Envelope.decode(#"{"type":"computer.commands","id":"e","ts":1,"data":{"cmds":[{"cmd_id":"c_1","line":"press #3","element":{"table":"e4","n":3}}]}}"#)
        let c = try w.payload(CommandsEvent.self).cmds[0]
        #expect(c.element == WireCommand.ElementRef(table: "e4", n: 3))
        let msg = AXElements(table: "e1", frameSeq: 9, frame: [872, 576],
                             elements: [AXElementInfo(role: "AXButton", title: "Search", x: 1, y: 2, w: 3, h: 4, n: 1)])
        let json = try Envelope(type: EventType.axElements, ts: 0, data: JSONValue.from(msg)).encoded()
        #expect(json.contains(#""n":1"#) && json.contains(#""frame_seq":9"#) && !json.contains("enabled") && !json.contains("unchanged"))
        #expect(OpenSkydive.capabilities.contains("ax.elements"))
    }
}
