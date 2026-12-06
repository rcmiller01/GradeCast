import Foundation

public final class EphemeralAccountTransport: NSObject, AccountTransport, URLSessionTaskDelegate, @unchecked Sendable {
    private let origin: AccountOrigin
    private let session: URLSession
    private let redirectGuard: RedirectGuard

    public convenience init(origin: AccountOrigin) {
        self.init(origin: origin, protocolClasses: nil)
    }

    /// Internal injection is only for URLProtocol fixtures, not alternate live sessions.
    init(origin: AccountOrigin, protocolClasses: [AnyClass]?) {
        self.origin = origin
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCredentialStorage = nil
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 60
        if let protocolClasses { config.protocolClasses = protocolClasses }
        let guardDelegate = RedirectGuard()
        self.redirectGuard = guardDelegate
        session = URLSession(configuration: config, delegate: guardDelegate, delegateQueue: nil)
        super.init()
    }

    deinit { session.invalidateAndCancel() }

    public func send(_ request: AuthRequest) async throws -> AuthResponse {
        try origin.validate(request.url, action: request.action)
        var wire = URLRequest(url: request.url)
        wire.httpMethod = "POST"
        wire.httpBody = request.body
        wire.setValue("application/json", forHTTPHeaderField: "Content-Type")
        wire.setValue("application/json", forHTTPHeaderField: "Accept")
        wire.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        do {
            let (data, response) = try await session.data(for: wire)
            guard let http = response as? HTTPURLResponse, let url = http.url,
                  data.count <= 64 * 1024 else { throw AccountFailure.invalidResponse }
            try origin.validate(url, action: request.action)
            guard !(300..<400).contains(http.statusCode) else { throw AccountFailure.untrustedOrigin }
            return AuthResponse(status: http.statusCode, url: url, body: data)
        } catch let error as AccountFailure { throw error }
        catch { throw AccountFailure.transportInterrupted }
    }
}

final class RedirectGuard: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil) // Reject even same-origin redirects before replay.
    }
}
