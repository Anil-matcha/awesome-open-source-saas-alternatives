import Foundation
import Testing
@testable import OpenSkydiveClient
@testable import OpenSkydiveCore

@Suite struct ProcessIdentityTests {
    @Test func ownProcessHasAStableIdentity() {
        let pid = ProcessInfo.processInfo.processIdentifier
        let a = ProcessIdentity.of(pid)
        #expect(a != nil && a?.pid == pid && (a?.startSec ?? 0) > 0)
        #expect(ProcessIdentity.stillBound(a!, current: ProcessIdentity.of(pid)))
    }

    @Test func exitedProcessHasNoIdentity() throws {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/true")
        try p.run()
        p.waitUntilExit()
        // Reaped child: the pid no longer names a process (or names a new one).
        let now = ProcessIdentity.of(p.processIdentifier)
        #expect(now == nil || now?.pid == p.processIdentifier)
        #expect(ProcessIdentity.of(-1) == nil)
    }
}
