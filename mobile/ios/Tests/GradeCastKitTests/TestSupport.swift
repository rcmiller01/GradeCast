import Foundation
@testable import GradeCastKit
@testable import SuppliedPhotoAccount

let apiBase = URL(string: "https://capture.example.invalid")!
let webBase = URL(string: "https://audit.example.invalid")!

/// Answers each request from a table of (method, path) -> (status, JSON body) and records what was sent.
final class FakeHTTP: HTTPClient, @unchecked Sendable {
    struct Sent { let method: String; let path: String; let query: String?; let headers: [String: String]; let body: [String: Any]? }
    private let lock = NSLock()
    private var answers: [String: (Int, Data)] = [:]
    private(set) var sent: [Sent] = []
    var offline = false

    func answer(_ method: String, _ path: String, status: Int = 200, json: Any) {
        lock.lock(); defer { lock.unlock() }
        answers["\(method) \(path)"] = (status, try! JSONSerialization.data(withJSONObject: json))
    }

    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        if offline { throw URLError(.notConnectedToInternet) }
        let url = request.url!
        let body = request.httpBody.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
        lock.lock()
        sent.append(Sent(method: request.httpMethod ?? "GET", path: url.path, query: url.query,
                         headers: request.allHTTPHeaderFields ?? [:], body: body))
        let answer = answers["\(request.httpMethod ?? "GET") \(url.path)"]
        lock.unlock()
        let (status, data) = answer ?? (404, Data(#"{"detail":"Not Found"}"#.utf8))
        return (data, HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!)
    }

    func last(_ path: String) -> Sent? { lock.lock(); defer { lock.unlock() }; return sent.last { $0.path == path } }
}

func jwt(_ subject: String, expires: Date = Date().addingTimeInterval(3600)) -> String {
    let data = try! JSONSerialization.data(withJSONObject: ["sub": subject, "exp": expires.timeIntervalSince1970, "type": "access"], options: [.sortedKeys])
    let encoded = data.base64EncodedString().replacingOccurrences(of: "+", with: "-")
        .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    return "synthetic.\(encoded).unsigned-test-fixture"
}

final class MemoryVault: CredentialVault, @unchecked Sendable {
    private let lock = NSLock()
    private var value: AccountCredentials?
    init(_ value: AccountCredentials? = nil) { self.value = value }
    func load() throws -> AccountCredentials? { lock.lock(); defer { lock.unlock() }; return value }
    func save(_ credentials: AccountCredentials) throws { lock.lock(); defer { lock.unlock() }; value = credentials }
    func clear() throws { lock.lock(); defer { lock.unlock() }; value = nil }
}

/// The auth transport for login/refresh/logout: a fixed answer per action.
final class FakeAuthTransport: AccountTransport, @unchecked Sendable {
    private let lock = NSLock()
    var replies: [AuthAction: (Int, [String: Any])] = [:]
    private(set) var actions: [AuthAction] = []
    /// The JSON body of each request, in order, beside `actions`.
    private(set) var bodies: [[String: Any]] = []
    func send(_ request: AuthRequest) async throws -> AuthResponse {
        lock.lock(); defer { lock.unlock() }
        actions.append(request.action)
        bodies.append((try? JSONSerialization.jsonObject(with: request.body) as? [String: Any]) ?? [:])
        let (status, body) = replies[request.action] ?? (500, [:])
        return AuthResponse(status: status, url: request.url, body: try JSONSerialization.data(withJSONObject: body))
    }
}

func origin() -> AccountOrigin { try! AccountOrigin(apiBase) }

func storedCredentials(_ subject: String = "owner-A") -> AccountCredentials {
    AccountCredentials(origin: origin().identifier, subject: subject, accessToken: jwt(subject),
                       refreshToken: "synthetic-refresh", accessExpiresAt: Date().addingTimeInterval(1800))
}

func loginReply(_ subject: String, email: String = "owner@example.invalid") -> [String: Any] {
    ["access_token": jwt(subject), "refresh_token": "synthetic-refresh-\(subject)", "token_type": "bearer",
     "expires_in": 1800, "user": ["sub": subject, "email": email]]
}

/// UserDefaults in a suite of its own per test.
func scratchDefaults() -> UserDefaults {
    let name = "gradecast-tests-\(UUID().uuidString)"
    let defaults = UserDefaults(suiteName: name)!
    defaults.removePersistentDomain(forName: name)
    return defaults
}
