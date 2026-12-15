import Foundation
import Testing
@testable import OpenSkydiveCore

/// Every example in the machine-readable protocol (protocol/openskydive-protocol.v1.json)
/// decodes into the Swift type the spec names for it (`x-swift`), and client
/// payloads the app builds encode only keys the spec knows.
/// tests/test_protocol_spec.py checks the same file against the brain and the
/// field lists in Protocol.swift.
@Suite struct ProtocolSpecTests {
    static func specURL() throws -> URL {
        var dir = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        for _ in 0..<6 {
            let candidate = dir.appendingPathComponent("protocol/openskydive-protocol.v1.json")
            if FileManager.default.fileExists(atPath: candidate.path) { return candidate }
            dir = dir.deletingLastPathComponent()
        }
        throw CocoaError(.fileNoSuchFile)
    }

    static func defs() throws -> [String: [String: Any]] {
        let spec = try JSONSerialization.jsonObject(with: Data(contentsOf: specURL())) as? [String: Any]
        return spec?["$defs"] as? [String: [String: Any]] ?? [:]
    }

    static let decoders: [String: (Data) throws -> Void] = [
        "SessionCreate": { _ = try JSONDecoder().decode(SessionCreate.self, from: $0) },
        "DisplayInfo": { _ = try JSONDecoder().decode(DisplayInfo.self, from: $0) },
        "CommandResults": { _ = try JSONDecoder().decode(CommandResults.self, from: $0) },
        "CommandResult": { _ = try JSONDecoder().decode(CommandResult.self, from: $0) },
        "InputNack": { _ = try JSONDecoder().decode(InputNack.self, from: $0) },
        "ConfirmReply": { _ = try JSONDecoder().decode(ConfirmReply.self, from: $0) },
        "DrawEvent": { _ = try JSONDecoder().decode(DrawEvent.self, from: $0) },
        "InputTextAppend": { _ = try JSONDecoder().decode(InputTextAppend.self, from: $0) },
        "ClientState": { _ = try JSONDecoder().decode(ClientState.self, from: $0) },
        "FrameMeta": { _ = try JSONDecoder().decode(FrameMeta.self, from: $0) },
        "LiveStart": { _ = try JSONDecoder().decode(LiveStart.self, from: $0) },
        "AXElementInfo": { _ = try JSONDecoder().decode(AXElementInfo.self, from: $0) },
        "AXResult": { _ = try JSONDecoder().decode(AXResult.self, from: $0) },
        "AXElements": { _ = try JSONDecoder().decode(AXElements.self, from: $0) },
        "SessionCreated": { _ = try JSONDecoder().decode(SessionCreated.self, from: $0) },
        "LabelUpdated": { _ = try JSONDecoder().decode(LabelUpdated.self, from: $0) },
        "CommandsEvent": { _ = try JSONDecoder().decode(CommandsEvent.self, from: $0) },
        "WireCommand": { _ = try JSONDecoder().decode(WireCommand.self, from: $0) },
        "SafetyEvent": { _ = try JSONDecoder().decode(SafetyEvent.self, from: $0) },
        "ConfirmRequest": { _ = try JSONDecoder().decode(ConfirmRequest.self, from: $0) },
        "InkDraw": { _ = try JSONDecoder().decode(InkDraw.self, from: $0) },
        "SayEvent": { _ = try JSONDecoder().decode(SayEvent.self, from: $0) },
        "TaskUpdated": { _ = try JSONDecoder().decode(TaskUpdated.self, from: $0) },
        "ClockReport": { _ = try JSONDecoder().decode(ClockReport.self, from: $0) },
        "ErrorEvent": { _ = try JSONDecoder().decode(ErrorEvent.self, from: $0) },
        "LiveState": { _ = try JSONDecoder().decode(LiveState.self, from: $0) },
        "LiveTranscript": { _ = try JSONDecoder().decode(LiveTranscript.self, from: $0) },
        "LiveActivity": { _ = try JSONDecoder().decode(LiveActivity.self, from: $0) },
        "AXQuery": { _ = try JSONDecoder().decode(AXQuery.self, from: $0) },
    ]

    @Test func everySpecExampleDecodesIntoItsSwiftType() throws {
        let defs = try Self.defs()
        var decoded = 0
        for (name, def) in defs {
            guard let swift = def["x-swift"] as? String else { continue }
            let decode = try #require(Self.decoders[swift], "no Swift decoder registered for \(swift) (\(name))")
            for example in def["examples"] as? [Any] ?? [] {
                try decode(JSONSerialization.data(withJSONObject: example))
                decoded += 1
            }
        }
        #expect(decoded >= 25)
        #expect(Set(defs.values.compactMap { $0["x-swift"] as? String }) == Set(Self.decoders.keys))
    }

    @Test func clientPayloadsEncodeOnlySpecKeys() throws {
        let defs = try Self.defs()
        func keys(_ value: some Encodable) throws -> Set<String> {
            let obj = try JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as? [String: Any]
            return Set(obj?.keys ?? [:].keys)
        }
        func known(_ def: String) -> Set<String> {
            Set((defs[def]?["properties"] as? [String: Any])?.keys ?? [:].keys)
        }
        let create = SessionCreate(displays: [DisplayInfo(id: 1, widthPt: 10, heightPt: 10, scale: 2, originX: 0, originY: 0)],
                                   mode: .background, inputBackend: "ax+pid", targetApp: "FixtureApp")
        #expect(try keys(create).isSubset(of: known("SessionCreate")))
        let state = ClientState(held: [], frontmostApp: nil, pointerX: 1, pointerY: 2, axFocus: (role: "AXButton", title: "Go"))
        #expect(try keys(state).isSubset(of: known("ClientState")))
        let meta = FrameMeta(seq: 1, width: 2, height: 3, display: 1, scale: 2, changedRect: [], region: [0, 0, 1, 1], windows: 1)
        #expect(try keys(meta).isSubset(of: known("FrameMeta")))
        let el = AXElementInfo(role: "AXButton", title: "Go", x: 1, y: 2, w: 3, h: 4, n: 1, enabled: false)
        #expect(try keys(AXElements(table: "t", frameSeq: 1, frame: [2, 3], elements: [el], truncated: true)).isSubset(of: known("AXElements")))
        #expect(try keys(el).isSubset(of: known("AXElement")))
        #expect(try keys(CommandResult(cmdID: "c", ok: true, at: 1, error: "x", observed: [:])).isSubset(of: known("CommandResult")))
        #expect(try keys(InputNack(scope: .escape, cmdIDs: [], released: [])).isSubset(of: known("InputNack")))
    }
}
