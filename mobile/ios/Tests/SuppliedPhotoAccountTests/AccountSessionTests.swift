import Foundation
import XCTest
@testable import SuppliedPhotoAccount

private let instant = Date(timeIntervalSince1970: 2_000_000_000)
private let origin = try! AccountOrigin(URL(string: "https://accounts.example.invalid")!)

private func jwt(_ subject: String, expires: Date = instant.addingTimeInterval(3600), type: String = "access") -> String {
    let data = try! JSONSerialization.data(withJSONObject: ["sub": subject, "exp": expires.timeIntervalSince1970, "type": type], options: [.sortedKeys])
    let encoded = data.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    return "synthetic.\(encoded).unsigned-test-fixture"
}
private func reply(_ subject: String = "owner-A", refresh: String = "synthetic-refresh-new", user: Bool = false,
                   expiry: Int = 3600, token: String? = nil) -> [String: Any] {
    var value: [String: Any] = ["access_token": token ?? jwt(subject), "refresh_token": refresh,
                              "token_type": "bearer", "expires_in": expiry]
    if user { value["user"] = ["sub": subject, "email": "not-the-subject@example.invalid"] }
    return value
}
private func stored(_ subject: String = "owner-A", refresh: String? = "synthetic-refresh-old", expires: Date = instant) -> AccountCredentials {
    AccountCredentials(origin: origin.identifier, subject: subject, accessToken: jwt(subject), refreshToken: refresh, accessExpiresAt: expires)
}

private final class MemoryVault: CredentialVault, @unchecked Sendable {
    private let lock = NSLock()
    private var value: AccountCredentials?
    private var failure = false
    init(_ value: AccountCredentials? = nil) { self.value = value }
    func load() throws -> AccountCredentials? { lock.lock(); defer { lock.unlock() }; return value }
    func save(_ credentials: AccountCredentials) throws {
        lock.lock(); defer { lock.unlock() }
        if failure { throw NSError(domain: "synthetic-sensitive-storage-message", code: 1) }
        value = credentials
    }
    func clear() throws { lock.lock(); defer { lock.unlock() }; value = nil }
    func failSaving() { lock.lock(); defer { lock.unlock() }; failure = true }
}

private final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var date = instant
    func now() -> Date { lock.lock(); defer { lock.unlock() }; return date }
    func advance(_ seconds: TimeInterval) { lock.lock(); defer { lock.unlock() }; date.addTimeInterval(seconds) }
}

/// Controlled replies ignore cancellation deliberately: this tests the actor's
/// generation fence, independent of whether a real URLSession cancels promptly.
private actor GateTransport: AccountTransport {
    private var requests: [AuthRequest] = []
    private var pending: [Int: CheckedContinuation<AuthResponse, Error>] = [:]
    private var waiters: [(Int, CheckedContinuation<Void, Never>)] = []
    func send(_ request: AuthRequest) async throws -> AuthResponse {
        let index = requests.count
        requests.append(request)
        return try await withCheckedThrowingContinuation { continuation in
            pending[index] = continuation
            let ready = waiters.filter { requests.count >= $0.0 }
            waiters.removeAll { requests.count >= $0.0 }
            ready.forEach { $0.1.resume() }
        }
    }
    func waitFor(_ count: Int) async {
        if requests.count >= count { return }
        await withCheckedContinuation { waiters.append((count, $0)) }
    }
    var count: Int { requests.count }
    func request(_ index: Int) -> AuthRequest { requests[index] }
    func succeed(_ index: Int, _ body: [String: Any], status: Int = 200) throws {
        let request = requests[index]
        pending.removeValue(forKey: index)!.resume(returning: AuthResponse(status: status, url: request.url,
            body: try JSONSerialization.data(withJSONObject: body)))
    }
    func fail(_ index: Int) {
        pending.removeValue(forKey: index)!.resume(throwing: NSError(domain: "password-and-token-must-not-leak", code: 7))
    }
}

final class AccountSessionTests: XCTestCase {
    private func session(_ vault: MemoryVault, _ transport: GateTransport) throws -> AccountSession {
        try AccountSession(origin: origin, vault: vault, transport: transport, now: { instant })
    }
    private func failure<T>(_ expected: AccountFailure, _ action: () async throws -> T,
                            file: StaticString = #filePath, line: UInt = #line) async {
        do { _ = try await action(); XCTFail("Expected redacted account failure", file: file, line: line) }
        catch { XCTAssertEqual(error as? AccountFailure, expected, file: file, line: line) }
    }

    func testLoginExactNativeWireAndServerSubjectWithConservativeExpiry() async throws {
        let vault = MemoryVault(), transport = GateTransport()
        let account = try session(vault, transport)
        let login = Task { try await account.signIn(email: "typed@example.invalid", password: "synthetic-password", deviceID: "synthetic-device") }
        await transport.waitFor(1)
        let request = await transport.request(0)
        XCTAssertEqual(request.url.path, "/api/auth/login")
        XCTAssertEqual(try JSONSerialization.jsonObject(with: request.body) as? [String: String],
                       ["email": "typed@example.invalid", "password": "synthetic-password", "device_id": "synthetic-device", "client_type": "ios"])
        try await transport.succeed(0, reply(user: true, expiry: 600))
        let subject = try await login.value
        XCTAssertEqual(subject, "owner-A")
        let credentials = try XCTUnwrap(vault.load())
        XCTAssertEqual(credentials.accessExpiresAt, instant.addingTimeInterval(600))
        let authorization = try await account.runtimeAuthorizationProvider(for: subject)()
        XCTAssertEqual(authorization.subject, subject)
        let count = await transport.count
        XCTAssertEqual(count, 1)
        let encoded = String(data: try JSONEncoder().encode(credentials), encoding: .utf8)!
        XCTAssertFalse(encoded.contains("synthetic-password"))
        XCTAssertFalse(encoded.contains("typed@example.invalid"))
    }

    func testParallelRefreshIsSingleFlightAndRotatedTokenPersistsBeforeReturn() async throws {
        let vault = MemoryVault(stored()), transport = GateTransport()
        let account = try session(vault, transport)
        let callers = (0..<12).map { _ in Task { try await account.authorization(for: "owner-A") } }
        await transport.waitFor(1)
        XCTAssertNil(try vault.load()?.refreshToken, "Consumption must be durable before sending refresh")
        let request = await transport.request(0)
        XCTAssertEqual(request.url.path, "/api/auth/refresh")
        XCTAssertEqual(try JSONSerialization.jsonObject(with: request.body) as? [String: String],
                       ["refresh_token": "synthetic-refresh-old", "client_type": "ios"])
        try await transport.succeed(0, reply())
        for caller in callers { let value = try await caller.value; XCTAssertEqual(value.subject, "owner-A") }
        let count = await transport.count
        XCTAssertEqual(count, 1)
        XCTAssertEqual(try vault.load()?.refreshToken, "synthetic-refresh-new")
        let restored = try session(vault, GateTransport())
        let authorization = try await restored.authorization(for: "owner-A")
        XCTAssertEqual(authorization.accessToken, jwt("owner-A"))
    }

    func testLostRefreshReplyRequiresLoginAndNeverReplaysOldToken() async throws {
        let vault = MemoryVault(stored()), transport = GateTransport()
        let account = try session(vault, transport)
        let refresh = Task { try await account.authorization(for: "owner-A") }
        await transport.waitFor(1)
        let interruptedSnapshot = MemoryVault(try vault.load())
        let restarted = try session(interruptedSnapshot, GateTransport())
        let restoredSubject = await restarted.accountSubject
        XCTAssertNil(restoredSubject)
        XCTAssertNil(try interruptedSnapshot.load())
        await transport.fail(0)
        await failure(.transportInterrupted) { try await refresh.value }
        await failure(.authenticationRequired) { try await account.authorization(for: "owner-A") }
        let count = await transport.count
        XCTAssertEqual(count, 1)
        XCTAssertNil(try vault.load())
    }

    func testFailureToPersistConsumedMarkerSendsNoRefresh() async throws {
        let vault = MemoryVault(stored()), transport = GateTransport()
        let account = try session(vault, transport)
        vault.failSaving()
        await failure(.secureStorageUnavailable) { try await account.authorization(for: "owner-A") }
        let count = await transport.count
        XCTAssertEqual(count, 0)
        XCTAssertEqual(try vault.load()?.refreshToken, "synthetic-refresh-old")
    }

    func testSignOutDuringRefreshReportsUnconfirmedRevocationAndRejectsLateReply() async throws {
        let vault = MemoryVault(stored()), transport = GateTransport()
        let account = try session(vault, transport)
        let refresh = Task { try await account.authorization(for: "owner-A") }
        await transport.waitFor(1)
        let outcome = try await account.signOut()
        XCTAssertEqual(outcome, .localOnlyServerRevocationUnknown)
        XCTAssertNil(try vault.load())
        try await transport.succeed(0, reply())
        await failure(.accountChanged) { try await refresh.value }
        XCTAssertNil(try vault.load())
        await failure(.authenticationRequired) { try await account.authorization(for: "owner-A") }
    }

    func testAccountSwitchFencesLateRefreshAndOldProvider() async throws {
        let vault = MemoryVault(stored()), transport = GateTransport()
        let account = try session(vault, transport)
        let provider = account.runtimeAuthorizationProvider(for: "owner-A")
        let refresh = Task { try await provider() }
        await transport.waitFor(1)
        let login = Task { try await account.signIn(email: "B@example.invalid", password: "synthetic") }
        await transport.waitFor(2)
        try await transport.succeed(1, reply("owner-B", user: true))
        _ = try await login.value
        try await transport.succeed(0, reply())
        await failure(.accountChanged) { try await refresh.value }
        await failure(.accountChanged) { try await provider() }
        XCTAssertEqual(try vault.load()?.subject, "owner-B")
    }

    func testOverlappingLoginsCannotRestoreOldOwnerEvenWhenCancellationIgnored() async throws {
        let vault = MemoryVault(), transport = GateTransport()
        let account = try session(vault, transport)
        let old = Task { try await account.signIn(email: "A@example.invalid", password: "old") }
        await transport.waitFor(1)
        let new = Task { try await account.signIn(email: "B@example.invalid", password: "new") }
        await transport.waitFor(2)
        try await transport.succeed(1, reply("owner-B", user: true))
        _ = try await new.value
        try await transport.succeed(0, reply(user: true))
        await failure(.accountChanged) { try await old.value }
        XCTAssertEqual(try vault.load()?.subject, "owner-B")
    }

    func testLogoutClearsLocallyBeforeRequestAndReportsNetworkFailure() async throws {
        let vault = MemoryVault(stored(expires: instant.addingTimeInterval(600))), transport = GateTransport()
        let account = try session(vault, transport)
        let logout = Task { try await account.signOut() }
        await transport.waitFor(1)
        XCTAssertNil(try vault.load())
        let request = await transport.request(0)
        XCTAssertEqual(request.url.path, "/api/auth/logout")
        XCTAssertEqual(try JSONSerialization.jsonObject(with: request.body) as? [String: String], ["refresh_token": "synthetic-refresh-old"])
        await failure(.authenticationRequired) { try await account.authorization(for: "owner-A") }
        await transport.fail(0)
        await failure(.transportInterrupted) { try await logout.value }
    }

    func testLogoutAcknowledgmentIsDistinctFromAlreadySignedOut() async throws {
        let transport = GateTransport(), vault = MemoryVault(stored())
        let controlled = try session(vault, transport)
        let logout = Task { try await controlled.signOut() }
        await transport.waitFor(1)
        try await transport.succeed(0, ["message": "Logged out successfully"])
        let result = try await logout.value
        XCTAssertEqual(result, .serverRevocationAcknowledged)
        let second = try await controlled.signOut()
        XCTAssertEqual(second, .alreadySignedOut)
    }

    func testSignOutDuringLoginReportsUnknownRevocationAndLateReplyCannotSignIn() async throws {
        let vault = MemoryVault(), transport = GateTransport()
        let account = try session(vault, transport)
        let login = Task { try await account.signIn(email: "A@example.invalid", password: "synthetic") }
        await transport.waitFor(1)
        let outcome = try await account.signOut()
        XCTAssertEqual(outcome, .localOnlyServerRevocationUnknown)
        try await transport.succeed(0, reply(user: true))
        await failure(.accountChanged) { try await login.value }
        XCTAssertNil(try vault.load())
    }

    func testRotatedCredentialPersistenceFailureDoesNotReturnBearer() async throws {
        let vault = MemoryVault(stored()), transport = GateTransport()
        let account = try session(vault, transport)
        let refresh = Task { try await account.authorization(for: "owner-A") }
        await transport.waitFor(1)
        vault.failSaving()
        try await transport.succeed(0, reply())
        await failure(.secureStorageUnavailable) { try await refresh.value }
        await failure(.authenticationRequired) { try await account.authorization(for: "owner-A") }
        XCTAssertNil(try vault.load())
    }

    func testInvalidLoginResponsesNeverAcquireAuthority() async throws {
        var wrongType = reply(user: true); wrongType["token_type"] = "cookie"
        var missingRefresh = reply(user: true); missingRefresh.removeValue(forKey: "refresh_token")
        let cases = [reply(user: false), reply(user: true, expiry: 0), wrongType, missingRefresh,
                     reply(user: true, token: jwt("wrong-owner")), reply(user: true, token: jwt("owner-A", expires: instant)),
                     reply(user: true, token: jwt("owner-A", type: "refresh"))]
        for body in cases {
            let vault = MemoryVault(), transport = GateTransport()
            let account = try session(vault, transport)
            let login = Task { try await account.signIn(email: "A@example.invalid", password: "synthetic") }
            await transport.waitFor(1)
            try await transport.succeed(0, body)
            await failure(.invalidResponse) { try await login.value }
            XCTAssertNil(try vault.load())
        }
    }

    func testRefreshRejectsUnrotatedOrWrongSubjectReply() async throws {
        for body in [reply(refresh: "synthetic-refresh-old"), reply("owner-B"), reply("owner-B", user: true)] {
            let vault = MemoryVault(stored()), transport = GateTransport()
            let account = try session(vault, transport)
            let refresh = Task { try await account.authorization(for: "owner-A") }
            await transport.waitFor(1)
            try await transport.succeed(0, body)
            await failure(.invalidResponse) { try await refresh.value }
            XCTAssertNil(try vault.load())
        }
    }

    func testWrongStoredOriginRejectedWithoutNetworkOrKeychain() throws {
        let wrong = AccountCredentials(origin: "https://other.example.invalid", subject: "owner-A", accessToken: jwt("owner-A"), refreshToken: "synthetic", accessExpiresAt: instant)
        XCTAssertThrowsError(try session(MemoryVault(wrong), GateTransport())) { XCTAssertEqual($0 as? AccountFailure, .untrustedOrigin) }
    }

    @MainActor
    func testPasswordClearedBeforeSuspensionAndRawErrorRedacted() async throws {
        let transport = GateTransport(), vault = MemoryVault()
        let account = try session(vault, transport)
        let form = AccountLoginForm()
        form.email = "A@example.invalid"; form.password = "synthetic-sensitive-password"
        let task = Task { await form.submit(to: account) }
        await transport.waitFor(1)
        XCTAssertEqual(form.password, "")
        XCTAssertTrue(form.isSubmitting)
        await transport.fail(0)
        let value = await task.value
        XCTAssertNil(value)
        XCTAssertEqual(form.errorMessage, AccountFailure.transportInterrupted.localizedDescription)
        XCTAssertFalse(form.isSubmitting)
    }

    func testDescriptionsRedactSecrets() throws {
        let credentials = stored()
        let request = AuthRequest(action: .login, url: origin.endpoint(.login), body: Data("synthetic-secret".utf8))
        let response = AuthResponse(status: 200, url: request.url, body: request.body)
        let auth = RuntimeAccountAuthorization(subject: "owner-A", accessToken: "synthetic-secret", isCurrent: { true })
        for description in [String(reflecting: credentials), String(reflecting: request), String(reflecting: response), String(reflecting: auth)] {
            XCTAssertTrue(description.contains("redacted"))
            XCTAssertFalse(description.contains("synthetic-secret"))
            XCTAssertFalse(description.contains("synthetic-refresh"))
        }
    }

    func testLeaseValidityDoesNotRefreshAfterAccessExpiresOrDuringConsumedRefresh() async throws {
        let vault = MemoryVault(stored(expires: instant.addingTimeInterval(60))), transport = GateTransport()
        let clock = TestClock()
        let account = try AccountSession(origin: origin, vault: vault, transport: transport, now: { clock.now() })
        let lease = try await account.authorization(for: "owner-A")
        clock.advance(120)
        let currentAfterExpiry = await lease.isCurrent()
        XCTAssertTrue(currentAfterExpiry)
        let before = await transport.count; XCTAssertEqual(before,0)
        let refresh = Task { try await account.authorization(for: "owner-A") }
        await transport.waitFor(1)
        XCTAssertNil(try vault.load()?.refreshToken)
        let currentDuringRefresh = await lease.isCurrent()
        XCTAssertTrue(currentDuringRefresh)
        let during = await transport.count; XCTAssertEqual(during,1)
        await transport.fail(0)
        await failure(.transportInterrupted) { try await refresh.value }
        let currentAfterAuthorityLost = await lease.isCurrent()
        XCTAssertFalse(currentAfterAuthorityLost)
    }

    func testLeaseIsInvalidAfterSameSubjectLogoutAndRelogin() async throws {
        let vault = MemoryVault(stored(expires: instant.addingTimeInterval(600))), transport = GateTransport()
        let account = try session(vault,transport)
        let old = try await account.authorization(for: "owner-A")
        let logout = Task { try await account.signOut() }
        await transport.waitFor(1)
        let signedOut = await old.isCurrent(); XCTAssertFalse(signedOut)
        try await transport.succeed(0,["message":"Logged out successfully"])
        _ = try await logout.value
        let login = Task { try await account.signIn(email:"same@example.invalid",password:"synthetic") }
        await transport.waitFor(2)
        try await transport.succeed(1,reply(user:true))
        _ = try await login.value
        let stale = await old.isCurrent(); XCTAssertFalse(stale)
        let new = try await account.authorization(for:"owner-A")
        let current = await new.isCurrent(); XCTAssertTrue(current)
    }
}
