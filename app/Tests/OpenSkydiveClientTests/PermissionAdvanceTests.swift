import OpenSkydiveClient
import Testing

@Test func pendingPermissionAdvanceDoesNotSkipAnotherPage() async {
    var approvedPage: Int? = 0
    #expect(!(await PermissionAdvance.afterDelay(from: 0, delay: {
        approvedPage = 1
    }, current: { approvedPage })))
}

@Test func revokedPermissionDoesNotAdvanceThePage() async {
    var approvedPage: Int? = 0
    #expect(!(await PermissionAdvance.afterDelay(from: 0, delay: {
        approvedPage = nil
    }, current: { approvedPage })))
}

@Test func stillGrantedPermissionAdvancesOnceTheDelayFinishes() async {
    #expect(await PermissionAdvance.afterDelay(from: 0, delay: {}, current: { 0 }))
    #expect(!(await PermissionAdvance.afterDelay(from: 0, delay: {
        throw CancellationError()
    }, current: { 0 })))
}
