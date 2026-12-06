import Foundation

/// One actor/vault owner per configured origin. Host must suspend old-account
/// uploads before sign-in/logout. A provider is permanently bound to its owner.
public actor AccountSession {
    private let origin: AccountOrigin
    private let vault: any CredentialVault
    private let transport: any AccountTransport
    private let now: @Sendable () -> Date
    private var credentials: AccountCredentials?
    private var generation: UInt64 = 0
    private var refreshTask: Task<AccountCredentials, Error>?
    private var loginTask: Task<TokenReply, Error>?

    public init(origin: AccountOrigin, vault: any CredentialVault,
                transport: any AccountTransport, now: @escaping @Sendable () -> Date = { Date() }) throws {
        self.origin = origin; self.vault = vault; self.transport = transport; self.now = now
        let stored: AccountCredentials?
        do { stored = try vault.load() } catch { throw AccountFailure.secureStorageUnavailable }
        if let stored {
            guard stored.origin == origin.identifier else { throw AccountFailure.untrustedOrigin }
            // nil marks a refresh consumed before interruption. Never replay it.
            if stored.refreshToken == nil {
                do { try vault.clear() } catch { throw AccountFailure.secureStorageUnavailable }
                credentials = nil
            } else {
                let claims = try AccessClaims.read(stored.accessToken)
                guard claims.sub == stored.subject, stored.accessExpiresAt.timeIntervalSince1970.isFinite,
                      stored.accessExpiresAt.timeIntervalSince1970 <= claims.exp,
                      Self.validSecret(stored.refreshToken!)
                else { throw AccountFailure.invalidResponse }
                credentials = stored
            }
        }
    }

    public var accountSubject: String? { credentials?.subject }

    public nonisolated func runtimeAuthorizationProvider(for expectedSubject: String) -> RuntimeAuthorizationProvider {
        { try await self.authorization(for: expectedSubject) }
    }

    @discardableResult
    public func signIn(email: String, password: String, deviceID: String? = nil) async throws -> String {
        guard !email.isEmpty, !password.isEmpty, email.utf8.count <= 320,
              password.utf8.count <= 16384 else { throw AccountFailure.invalidInput }
        var body: [String: String] = ["email": email, "password": password, "client_type": "ios"]
        if let deviceID { body["device_id"] = deviceID }
        let request = try makeRequest(.login, body)
        body.removeAll(keepingCapacity: false)
        return try await exchange(request, refusalsVisible: false).subject
    }

    /// Signs in with a provider (`providerApple`, `providerGoogle`, `providerRedeem`): the answer is the same
    /// token pair as a password sign-in and is kept the same way. A 4xx answer is thrown as `AccountRefusal`
    /// with the server's body, so the caller can read `signup_required` and the server's words.
    @discardableResult
    public func signIn(provider action: AuthAction, json: [String: Any]) async throws -> AccountSignIn {
        guard [.providerApple, .providerGoogle, .providerRedeem].contains(action),
              JSONSerialization.isValidJSONObject(json) else { throw AccountFailure.invalidInput }
        let request = AuthRequest(action: action, url: origin.endpoint(action),
                                  body: try JSONSerialization.data(withJSONObject: json))
        return try await exchange(request, refusalsVisible: true)
    }

    private func exchange(_ request: AuthRequest, refusalsVisible: Bool) async throws -> AccountSignIn {
        try invalidateLocally()
        let epoch = generation
        let started = now()
        let task = Task { [transport, origin] in
            try await Self.tokenReply(transport: transport, origin: origin, request: request, refusalsVisible: refusalsVisible)
        }
        loginTask = task
        do {
            let reply = try await task.value
            guard epoch == generation else { throw AccountFailure.accountChanged }
            guard let subject = reply.user?.sub, !subject.isEmpty else { throw AccountFailure.invalidResponse }
            let next = try makeCredentials(reply, subject: subject, started: started)
            try save(next)
            credentials = next; loginTask = nil
            return AccountSignIn(subject: subject, email: reply.user?.email)
        } catch {
            guard epoch == generation else { throw AccountFailure.accountChanged }
            loginTask = nil; credentials = nil
            if let refusal = error as? AccountRefusal { throw refusal }
            throw Self.redacted(error)
        }
    }

    public func authorization(for expectedSubject: String) async throws -> RuntimeAccountAuthorization {
        guard !expectedSubject.isEmpty, let current = credentials, loginTask == nil
        else { throw AccountFailure.authenticationRequired }
        guard current.subject == expectedSubject else { throw AccountFailure.accountChanged }
        let epoch = generation
        let selected: AccountCredentials
        if let task = refreshTask {
            selected = try await task.value
        } else if current.accessExpiresAt.timeIntervalSince(now()) > 30 {
            selected = current
        } else {
            guard current.refreshToken != nil else { throw AccountFailure.authenticationRequired }
            // Durable consumption precedes the HTTP request. The old token may
            // already be rotated if the process dies or its reply is lost.
            let consumed = AccountCredentials(origin: current.origin, subject: current.subject,
                accessToken: current.accessToken, refreshToken: nil, accessExpiresAt: current.accessExpiresAt)
            try save(consumed)
            credentials = consumed
            let task = Task { try await self.performRefresh(current, epoch: epoch) }
            refreshTask = task
            selected = try await task.value
        }
        guard epoch == generation, credentials?.subject == expectedSubject, selected.subject == expectedSubject
        else { throw AccountFailure.accountChanged }
        guard selected.accessExpiresAt > now() else { throw AccountFailure.authenticationRequired }
        return RuntimeAccountAuthorization(subject: expectedSubject, accessToken: selected.accessToken,
            isCurrent: { await self.isCurrentAuthorization(epoch: epoch, subject: expectedSubject) })
    }

    private func isCurrentAuthorization(epoch: UInt64, subject: String) -> Bool {
        generation == epoch && credentials?.subject == subject && loginTask == nil
    }

    private func performRefresh(_ previous: AccountCredentials, epoch: UInt64) async throws -> AccountCredentials {
        do {
            guard epoch == generation, let token = previous.refreshToken, !Task.isCancelled
            else { throw AccountFailure.accountChanged }
            let started = now()
            let request = try makeRequest(.refresh, ["refresh_token": token, "client_type": "ios"])
            let reply = try await Self.tokenReply(transport: transport, origin: origin, request: request)
            guard epoch == generation else { throw AccountFailure.accountChanged }
            guard reply.refreshToken != token,
                  reply.user.map({ $0.sub == previous.subject }) ?? true
            else { throw AccountFailure.invalidResponse }
            let next = try makeCredentials(reply, subject: previous.subject, started: started)
            try save(next)
            credentials = next; refreshTask = nil
            return next
        } catch {
            guard epoch == generation else { throw AccountFailure.accountChanged }
            credentials = nil; refreshTask = nil
            // A consumed marker remains fail-closed even if deletion fails.
            do { try vault.clear() } catch { throw AccountFailure.secureStorageUnavailable }
            throw Self.redacted(error)
        }
    }

    /// Clears local authority before awaiting server revocation. On a network
    /// error local sign-out remains effective, but server revocation is unknown.
    @discardableResult
    public func signOut() async throws -> SignOutOutcome {
        let refresh = credentials?.refreshToken
        let hadAuthority = credentials != nil || loginTask != nil || refreshTask != nil
        try invalidateLocally()
        if let refresh {
            let request = try makeRequest(.logout, ["refresh_token": refresh])
            let response: AuthResponse
            do { response = try await transport.send(request) }
            catch { throw Self.redacted(error) }
            try origin.validate(response.url, action: .logout)
            guard (200..<300).contains(response.status) else { throw AccountFailure.serverUnavailable }
            return .serverRevocationAcknowledged
        }
        return hadAuthority ? .localOnlyServerRevocationUnknown : .alreadySignedOut
    }

    /// Forgets this phone's sign-in without asking the server: for after the server itself ended every sign-in
    /// (sign-out everywhere, account deletion), when there is nothing left to revoke.
    public func forgetLocally() throws {
        try invalidateLocally()
    }

    private func invalidateLocally() throws {
        generation &+= 1
        loginTask?.cancel(); loginTask = nil
        refreshTask?.cancel(); refreshTask = nil
        credentials = nil
        do { try vault.clear() } catch { throw AccountFailure.secureStorageUnavailable }
    }

    private func save(_ value: AccountCredentials) throws {
        do { try vault.save(value) } catch { throw AccountFailure.secureStorageUnavailable }
    }

    private func makeRequest(_ action: AuthAction, _ body: [String: String]) throws -> AuthRequest {
        AuthRequest(action: action, url: origin.endpoint(action), body: try JSONSerialization.data(withJSONObject: body))
    }

    private func makeCredentials(_ reply: TokenReply, subject: String, started: Date) throws -> AccountCredentials {
        guard reply.tokenType.lowercased() == "bearer", reply.expiresIn > 0, Self.validSecret(reply.refreshToken)
        else { throw AccountFailure.invalidResponse }
        // These are response-coherence/expiry checks, not local JWT signature
        // verification. Server user.sub owns identity; HTTPS owns response trust.
        let claims = try AccessClaims.read(reply.accessToken)
        guard claims.sub == subject else { throw AccountFailure.invalidResponse }
        let expiry = min(started.addingTimeInterval(TimeInterval(reply.expiresIn)), Date(timeIntervalSince1970: claims.exp))
        guard expiry > now() else { throw AccountFailure.invalidResponse }
        return AccountCredentials(origin: origin.identifier, subject: subject,
            accessToken: reply.accessToken, refreshToken: reply.refreshToken, accessExpiresAt: expiry)
    }

    private static func validSecret(_ value: String) -> Bool {
        !value.isEmpty && value.utf8.count <= 16384 && value.allSatisfy { $0.isASCII && !$0.isWhitespace && !$0.isNewline }
    }

    private static func tokenReply(transport: any AccountTransport, origin: AccountOrigin, request: AuthRequest,
                                   refusalsVisible: Bool = false) async throws -> TokenReply {
        let response: AuthResponse
        do { response = try await transport.send(request) }
        catch { throw redacted(error) }
        try origin.validate(response.url, action: request.action)
        guard response.body.count <= 64 * 1024 else { throw AccountFailure.invalidResponse }
        if refusalsVisible, (400..<500).contains(response.status) {
            throw AccountRefusal(status: response.status, body: response.body)
        }
        if response.status == 401 || response.status == 403 { throw AccountFailure.authenticationRequired }
        guard (200..<300).contains(response.status) else {
            throw (300..<400).contains(response.status) ? AccountFailure.untrustedOrigin : AccountFailure.serverUnavailable
        }
        guard let value = try? JSONDecoder().decode(TokenReply.self, from: response.body)
        else { throw AccountFailure.invalidResponse }
        return value
    }

    private static func redacted(_ error: Error) -> AccountFailure {
        error as? AccountFailure ?? .transportInterrupted
    }
}
