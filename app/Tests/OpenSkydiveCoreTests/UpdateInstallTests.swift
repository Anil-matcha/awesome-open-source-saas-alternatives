import Foundation
import Security
import Testing
@testable import OpenSkydiveCore

/// Tiny app bundles in a temp folder (never /Applications). The DMG is a
/// plain folder "mounted" by copying, and signatures come from a file inside
/// each bundle, so team-ID rules are tested without certificates. One test
/// uses the real checker on an ad-hoc signed bundle.
@Suite(.serialized) struct UpdateInstallTests {
    struct FolderMounter: UpdateInstall.DiskImageMounting {
        func attach(_ dmg: URL, at mountPoint: URL) throws -> String? {
            let fm = FileManager.default
            try? fm.removeItem(at: mountPoint)
            try fm.copyItem(at: dmg, to: mountPoint)
            return nil
        }
        func detach(_ mountPoint: URL, device: String?) { try? FileManager.default.removeItem(at: mountPoint) }
    }

    /// Contents/Resources/sig.txt = "valid TEAM" (Developer ID, Apple anchor) |
    /// "selfsigned TEAM" (a team ID in a certificate Apple did not issue) |
    /// "tampered TEAM" (a Developer ID app whose signature no longer verifies) |
    /// "valid adhoc" | "broken". With `team`, only a Developer ID of that team is valid.
    struct FileSigner: UpdateInstall.SignatureChecking {
        func signature(of bundle: URL, team: String?) -> UpdateInstall.Signature {
            let s = (try? String(contentsOf: bundle.appendingPathComponent("Contents/Resources/sig.txt"), encoding: .utf8)) ?? "broken"
            let parts = s.split(separator: " ").map(String.init)
            // A Developer ID app changed on disk: the team is still readable, nothing verifies.
            if parts.first == "tampered", parts.count == 2 { return .init(valid: false, teamID: parts[1], adhoc: false) }
            guard ["valid", "selfsigned"].contains(parts.first ?? ""), parts.count == 2 else { return .unsigned }
            if parts[1] == "adhoc" { return .init(valid: team == nil, teamID: nil, adhoc: true) }
            let anchored = parts[0] == "valid" && parts[1] == team
            return .init(valid: team == nil || anchored, teamID: parts[1], adhoc: false)
        }
    }

    let root: URL
    let apps: URL  // stands in for /Applications
    let profile: URL
    let running: URL

    init() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("ff-update-\(UUID().uuidString.prefix(8))")
        apps = root.appendingPathComponent("Applications")
        profile = root.appendingPathComponent("profile")
        running = apps.appendingPathComponent("OpenSkydive.app")
        try FileManager.default.createDirectory(at: apps, withIntermediateDirectories: true)
    }

    @discardableResult
    static func makeApp(at url: URL, version: String, sig: String, id: String = "ai.openskydive.app") throws -> URL {
        let fm = FileManager.default
        try fm.createDirectory(at: url.appendingPathComponent("Contents/MacOS"), withIntermediateDirectories: true)
        try fm.createDirectory(at: url.appendingPathComponent("Contents/Resources"), withIntermediateDirectories: true)
        let plist: [String: Any] = ["CFBundleIdentifier": id, "CFBundleShortVersionString": version,
                                    "CFBundleExecutable": "OpenSkydive", "CFBundlePackageType": "APPL"]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: url.appendingPathComponent("Contents/Info.plist"))
        try "#!/bin/sh\necho \(version)\n".write(to: url.appendingPathComponent("Contents/MacOS/OpenSkydive"), atomically: true, encoding: .utf8)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.appendingPathComponent("Contents/MacOS/OpenSkydive").path)
        try sig.write(to: url.appendingPathComponent("Contents/Resources/sig.txt"), atomically: true, encoding: .utf8)
        return url
    }

    func dmg(version: String, sig: String, id: String = "ai.openskydive.app") throws -> URL {
        let d = root.appendingPathComponent("dmg-\(version)-\(UUID().uuidString.prefix(4))")
        try Self.makeApp(at: d.appendingPathComponent("OpenSkydive.app"), version: version, sig: sig, id: id)
        return d
    }

    func installer() -> UpdateInstaller {
        UpdateInstaller(profile: profile, signatures: FileSigner(), mounter: FolderMounter())
    }

    func version(_ app: URL) -> String? { UpdateInstaller.bundleInfo(app).version }

    func cleanup() { try? FileManager.default.removeItem(at: root) }

    // MARK: trust rules

    @Test func trustTable() {
        let team = UpdateInstall.Signature(valid: true, teamID: "ABCDE12345", adhoc: false)
        let other = UpdateInstall.Signature(valid: true, teamID: "ZZZZZ99999", adhoc: false)
        let adhoc = UpdateInstall.Signature(valid: true, teamID: nil, adhoc: true)
        #expect(UpdateInstall.trust(running: team, candidate: team, manifestTeamID: "ABCDE12345") == .accept(note: nil))
        guard case .refuse(let w1) = UpdateInstall.trust(running: team, candidate: other, manifestTeamID: "ABCDE12345") else {
            Issue.record("other team accepted"); return
        }
        #expect(w1.contains("different developer"))
        guard case .refuse(let w2) = UpdateInstall.trust(running: team, candidate: team, manifestTeamID: "ZZZZZ99999") else {
            Issue.record("manifest team mismatch accepted"); return
        }
        #expect(w2.contains("signed manifest names another developer"))
        if case .accept = UpdateInstall.trust(running: team, candidate: team, manifestTeamID: nil) { Issue.record("null manifest team accepted") }
        if case .accept = UpdateInstall.trust(running: team, candidate: adhoc, manifestTeamID: "ABCDE12345") { Issue.record("adhoc over team accepted") }
        if case .accept = UpdateInstall.trust(running: adhoc, candidate: .unsigned, manifestTeamID: nil) { Issue.record("broken accepted") }
        #expect(UpdateInstall.trust(running: adhoc, candidate: adhoc, manifestTeamID: nil) == .accept(note: UpdateInstall.adhocNote))
        #expect(UpdateInstall.adhocNote.contains("not notarized"))
        let tampered = UpdateInstall.Signature(valid: false, teamID: "ABCDE12345", adhoc: false)
        #expect(UpdateInstall.trust(running: tampered, candidate: adhoc, manifestTeamID: nil) == .refuse(UpdateInstall.runningBroken))
        #expect(UpdateInstall.trust(running: tampered, candidate: team, manifestTeamID: "ABCDE12345")
            == .refuse(UpdateInstall.runningBroken))
        #expect(UpdateInstall.runningBroken == "Your installed OpenSkydive's signature does not verify; reinstall from the releases page.")
    }

    // MARK: swap and rollback

    @Test func swapThenRollback() throws {
        defer { cleanup() }
        try Self.makeApp(at: running, version: "0.2.0", sig: "valid adhoc")
        let i = installer()
        let staged = try i.stage(dmg: try dmg(version: "0.3.0", sig: "valid adhoc"), runningApp: running,
                                 expectedVersion: "0.3.0", manifestTeamID: nil)
        #expect(staged.app.lastPathComponent == ".OpenSkydive-update.app")
        #expect(staged.app.deletingLastPathComponent().path == apps.path)
        #expect(staged.note == UpdateInstall.adhocNote)
        #expect(version(running) == "0.2.0")  // staging changes nothing yet
        let state = try i.install(staged, runningApp: running)
        #expect(version(running) == "0.3.0")
        #expect(version(i.previousApp) == "0.2.0")
        #expect(state.fromVersion == "0.2.0" && state.toVersion == "0.3.0")
        #expect(!FileManager.default.fileExists(atPath: staged.app.path))
        #expect(try FileManager.default.contentsOfDirectory(atPath: apps.path) == ["OpenSkydive.app"])

        i.recordLaunch(version: "0.3.0")
        #expect(i.recordBrain(ok: false, version: "0.3.0") == .watching(failures: 1))
        #expect(i.rollbackVersion == nil)
        #expect(i.recordBrain(ok: false, version: "0.3.0") == .offerRollback(to: "0.2.0"))
        #expect(i.rollbackVersion == "0.2.0")
        try i.rollback(runningApp: running)
        #expect(version(running) == "0.2.0")
        #expect(!FileManager.default.fileExists(atPath: i.previousApp.path))
        #expect(i.load() == nil)
        #expect(try FileManager.default.contentsOfDirectory(atPath: apps.path) == ["OpenSkydive.app"])
    }

    @Test func healthyBrainConfirmsAndNoRollbackIsOffered() throws {
        defer { cleanup() }
        try Self.makeApp(at: running, version: "0.2.0", sig: "valid adhoc")
        let i = installer()
        let s = try i.stage(dmg: try dmg(version: "0.3.0", sig: "valid adhoc"), runningApp: running,
                            expectedVersion: "0.3.0", manifestTeamID: nil)
        try i.install(s, runningApp: running)
        #expect(i.recordBrain(ok: false, version: "0.3.0") == .watching(failures: 1))
        #expect(i.recordBrain(ok: true, version: "0.3.0") == .confirmed)
        #expect(i.recordBrain(ok: false, version: "0.3.0") == .confirmed)  // a later failure is not the update's
        #expect(i.rollbackVersion == nil)
        #expect(i.recordBrain(ok: false, version: "9.9.9") == .nothingPending)
    }

    @Test func differentTeamIDRefusedAndAppUnchanged() throws {
        defer { cleanup() }
        try Self.makeApp(at: running, version: "0.2.0", sig: "valid ABCDE12345")
        let i = installer()
        #expect(throws: UpdateInstall.Failure.self) {
            try i.stage(dmg: try dmg(version: "0.3.0", sig: "valid ZZZZZ99999"), runningApp: running,
                        expectedVersion: "0.3.0", manifestTeamID: "ABCDE12345")
        }
        #expect(version(running) == "0.2.0")
        #expect(try FileManager.default.contentsOfDirectory(atPath: apps.path) == ["OpenSkydive.app"])
        // The same team with the manifest naming it is accepted.
        let ok = try i.stage(dmg: try dmg(version: "0.3.0", sig: "valid ABCDE12345"), runningApp: running,
                             expectedVersion: "0.3.0", manifestTeamID: "ABCDE12345")
        #expect(ok.note == nil)
    }

    @Test func otherRefusalsLeaveAppUnchanged() throws {
        defer { cleanup() }
        try Self.makeApp(at: running, version: "0.2.0", sig: "valid adhoc")
        let i = installer()
        let cases: [(URL, String, String)] = [
            (try dmg(version: "0.3.0", sig: "broken"), "0.3.0", "code signature is broken"),
            (try dmg(version: "0.3.0", sig: "valid adhoc", id: "com.evil.app"), "0.3.0", "not OpenSkydive"),
            (try dmg(version: "0.2.5", sig: "valid adhoc"), "0.3.0", "not 0.3.0"),
            (try dmg(version: "0.1.0", sig: "valid adhoc"), "0.1.0", "older version"),
        ]
        for (d, expected, words) in cases {
            do {
                _ = try i.stage(dmg: d, runningApp: running, expectedVersion: expected, manifestTeamID: nil)
                Issue.record("accepted: \(words)")
            } catch let f as UpdateInstall.Failure {
                #expect(f.message.contains(words), "\(f.message)")
            }
            #expect(version(running) == "0.2.0")
            #expect(try FileManager.default.contentsOfDirectory(atPath: apps.path) == ["OpenSkydive.app"])
        }
        let empty = root.appendingPathComponent("empty-dmg")
        try FileManager.default.createDirectory(at: empty, withIntermediateDirectories: true)
        #expect(throws: UpdateInstall.Failure.self) {
            try i.stage(dmg: empty, runningApp: running, expectedVersion: "0.3.0", manifestTeamID: nil)
        }
        let mounts = (try? FileManager.default.contentsOfDirectory(atPath: i.updatesDir.path)) ?? []
        #expect(mounts.isEmpty, "mount points left: \(mounts)")
    }

    @Test func stagedCopyTamperedBeforeInstallIsRefused() throws {
        defer { cleanup() }
        try Self.makeApp(at: running, version: "0.2.0", sig: "valid adhoc")
        let i = installer()
        let s = try i.stage(dmg: try dmg(version: "0.3.0", sig: "valid adhoc"), runningApp: running,
                            expectedVersion: "0.3.0", manifestTeamID: nil)
        try "broken".write(to: s.app.appendingPathComponent("Contents/Resources/sig.txt"), atomically: true, encoding: .utf8)
        #expect(throws: UpdateInstall.Failure.self) { try i.install(s, runningApp: running) }
        #expect(version(running) == "0.2.0")
    }

    // MARK: the real signature checker

    @Test func realCheckerReadsAdhocSignature() throws {
        defer { cleanup() }
        let app = try Self.makeApp(at: apps.appendingPathComponent("Signed.app"), version: "0.3.0", sig: "n/a")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/codesign")
        p.arguments = ["--force", "--sign", "-", app.path]
        p.standardError = FileHandle.nullDevice
        try p.run()
        p.waitUntilExit()
        try #require(p.terminationStatus == 0)
        let checker = UpdateInstall.SecSignatureChecker()
        let sig = checker.signature(of: app, team: nil)
        #expect(sig.valid && sig.adhoc && sig.teamID == nil)
        // Signed, but not by an Apple-issued Developer ID of that team: refused.
        #expect(!checker.signature(of: app, team: "ABCDE12345").valid)
        #expect(!checker.signature(of: app, team: "bad\" or true").valid)  // never reaches the requirement text
        try "changed".write(to: app.appendingPathComponent("Contents/MacOS/OpenSkydive"), atomically: true, encoding: .utf8)
        #expect(!checker.signature(of: app, team: nil).valid)
        #expect(!checker.signature(of: root.appendingPathComponent("missing.app"), team: nil).valid)
    }

    @Test func developerIDRequirementIsAppleAnchoredAndCompiles() throws {
        let text = try #require(UpdateInstall.developerIDRequirement(team: "ABCDE12345"))
        #expect(text == "anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] "
            + "and certificate leaf[subject.OU] = \"ABCDE12345\"")
        var req: SecRequirement?
        #expect(SecRequirementCreateWithString(text as CFString, [], &req) == errSecSuccess)
        for bad in ["", "abcde12345", "ABCDE1234", "ABCDE123456", "ABCDE\"1234", "ABCDE 1234"] {
            #expect(UpdateInstall.developerIDRequirement(team: bad) == nil, "\(bad)")
        }
    }

    @Test func selfSignedTeamIDIsNotTrusted() throws {
        defer { cleanup() }
        try Self.makeApp(at: running, version: "0.2.0", sig: "valid ABCDE12345")
        let i = installer()
        do {
            _ = try i.stage(dmg: try dmg(version: "0.3.0", sig: "selfsigned ABCDE12345"), runningApp: running,
                            expectedVersion: "0.3.0", manifestTeamID: "ABCDE12345")
            Issue.record("a self-signed certificate carrying the team ID was accepted")
        } catch let f as UpdateInstall.Failure {
            #expect(f.message.contains("code signature is broken"), "\(f.message)")
        }
        #expect(version(running) == "0.2.0")
        #expect(try FileManager.default.contentsOfDirectory(atPath: apps.path) == ["OpenSkydive.app"])
    }

    @Test func runningAppWithUnanchoredTeamFallsBackToTheManifestRule() throws {
        defer { cleanup() }
        try Self.makeApp(at: running, version: "0.2.0", sig: "selfsigned ABCDE12345")
        let s = try installer().stage(dmg: try dmg(version: "0.3.0", sig: "valid adhoc"), runningApp: running,
                                      expectedVersion: "0.3.0", manifestTeamID: nil)
        #expect(s.note == UpdateInstall.adhocNote)
    }

    @Test func tamperedRunningDeveloperIDAppRefusesEvenAnAdhocCandidate() throws {
        defer { cleanup() }
        try Self.makeApp(at: running, version: "0.2.0", sig: "tampered ABCDE12345")
        for sig in ["valid adhoc", "valid ABCDE12345"] {
            do {
                _ = try installer().stage(dmg: try dmg(version: "0.3.0", sig: sig), runningApp: running,
                                          expectedVersion: "0.3.0", manifestTeamID: "ABCDE12345")
                Issue.record("staged \(sig) over a tampered install")
            } catch let f as UpdateInstall.Failure {
                #expect(f.message == UpdateInstall.runningBroken, "\(f.message)")
            }
            #expect(version(running) == "0.2.0")
            #expect(try FileManager.default.contentsOfDirectory(atPath: apps.path) == ["OpenSkydive.app"])
        }
    }

    @Test func symlinkedAppInTheImageIsRefused() throws {
        defer { cleanup() }
        try Self.makeApp(at: running, version: "0.2.0", sig: "valid adhoc")
        let elsewhere = try Self.makeApp(at: root.appendingPathComponent("elsewhere/OpenSkydive.app"), version: "0.3.0",
                                         sig: "valid adhoc")
        let image = root.appendingPathComponent("dmg-link")
        try FileManager.default.createDirectory(at: image, withIntermediateDirectories: true)
        try FileManager.default.createSymbolicLink(at: image.appendingPathComponent("OpenSkydive.app"),
                                                   withDestinationURL: elsewhere)
        do {
            _ = try installer().stage(dmg: image, runningApp: running, expectedVersion: "0.3.0", manifestTeamID: nil)
            Issue.record("a symlinked OpenSkydive.app was staged")
        } catch let f as UpdateInstall.Failure {
            #expect(f.message.contains("a link or a file"), "\(f.message)")
        }
        #expect(try FileManager.default.contentsOfDirectory(atPath: apps.path) == ["OpenSkydive.app"])
    }

    @Test func wholeDiskFromAttachPlist() {
        let plist = """
        <?xml version="1.0" encoding="UTF-8"?>
        <plist version="1.0"><dict><key>system-entities</key><array>
        <dict><key>dev-entry</key><string>/dev/disk7</string></dict>
        <dict><key>dev-entry</key><string>/dev/disk7s1</string><key>mount-point</key><string>/m</string></dict>
        </array></dict></plist>
        """
        #expect(UpdateInstall.Hdiutil.wholeDisk(plist: Data(plist.utf8)) == "/dev/disk7")
        #expect(UpdateInstall.Hdiutil.wholeDisk(plist: Data("junk".utf8)) == nil)
    }
}
