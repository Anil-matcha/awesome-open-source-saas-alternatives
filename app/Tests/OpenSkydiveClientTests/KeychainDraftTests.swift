import OpenSkydiveClient
import Testing

@Test func failedKeyReplacementKeepsTheDraftForRetry() {
    var draft = KeychainDraft()
    draft.beginReplacement()
    draft.value = " example-value "
    #expect(draft.replacing)
    #expect(!draft.save { _ in false })
    #expect(draft.replacing)
    #expect(draft.saveFailed)
    #expect(draft.value == " example-value ")

    var written = ""
    #expect(draft.save { key in
        written = key
        return true
    })
    #expect(written == "example-value")
    #expect(!draft.replacing)
    #expect(!draft.saveFailed)
    #expect(draft.value.isEmpty)
}

@Test func whitespaceIsNotSentToKeychain() {
    var draft = KeychainDraft()
    draft.value = " \n"
    #expect(!draft.canSave)
    #expect(!draft.save { _ in
        Issue.record("Whitespace-only input reached the save operation")
        return true
    })
}
