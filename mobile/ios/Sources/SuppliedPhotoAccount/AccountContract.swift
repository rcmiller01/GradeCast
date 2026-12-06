import Foundation

public enum AccountFailure: String, Error, LocalizedError, Sendable {
    case invalidInput, authenticationRequired, accountChanged, invalidResponse
    case untrustedOrigin, transportInterrupted, serverUnavailable, secureStorageUnavailable

    public var errorDescription: String? {
        switch self {
        case .invalidInput: return "Enter your email and password."
        case .authenticationRequired: return "Sign in again to continue."
        case .accountChanged: return "The signed-in account changed. Reopen this account's work."
        case .invalidResponse: return "The sign-in response could not be verified. Please sign in again."
        case .untrustedOrigin: return "This account server is not permitted."
        case .transportInterrupted: return "The account connection was interrupted. Please sign in again if refresh was interrupted."
        case .serverUnavailable: return "The account server is temporarily unavailable."
        case .secureStorageUnavailable: return "Secure account storage is unavailable. Unlock this device and try again."
        }
    }
}

public struct AccountOrigin: Equatable, Sendable {
    public let baseURL: URL
    public var identifier: String { baseURL.absoluteString }

    public init(_ url: URL, allowLoopbackHTTPForTests: Bool = false) throws {
        guard var parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let host = parts.host?.lowercased(), !host.isEmpty,
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              parts.path.isEmpty || parts.path == "/",
              parts.scheme == "https" || (allowLoopbackHTTPForTests && parts.scheme == "http"
                  && ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host))
        else { throw AccountFailure.untrustedOrigin }
        parts.host = host
        if parts.port == (parts.scheme == "https" ? 443 : 80) { parts.port = nil }
        parts.path = ""
        guard let canonical = parts.url else { throw AccountFailure.untrustedOrigin }
        baseURL = canonical
    }

    func endpoint(_ action: AuthAction) -> URL { baseURL.appendingPathComponent("api/auth/" + action.rawValue) }
    func validate(_ url: URL, action: AuthAction) throws {
        guard url == endpoint(action) else { throw AccountFailure.untrustedOrigin }
    }
}

public enum AuthAction: String, Sendable {
    case login, refresh, logout
    /// Sign-in with a provider's identity token, and the browser hand-off's code (M5b contract).
    case providerApple = "provider/apple", providerGoogle = "provider/google", providerRedeem = "provider/redeem"
}

/// A provider sign-in the server answered with a 4xx (409 `signup_required`, 401, 403, ...). The body is kept so
/// the app can show the server's words; its description stays redacted.
public struct AccountRefusal: Error, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public let status: Int
    public let body: Data
    public init(status: Int, body: Data) { self.status = status; self.body = body }
    public var description: String { "AccountRefusal(status: \(status), body: <redacted>)" }
    public var debugDescription: String { description }
}

/// Who a sign-in signed in: the server's subject, and the account's email when the answer gave one.
public struct AccountSignIn: Sendable, Equatable {
    public let subject: String
    public let email: String?
}

public enum SignOutOutcome: Sendable, Equatable {
    case serverRevocationAcknowledged
    case localOnlyServerRevocationUnknown
    case alreadySignedOut
}

public struct AuthRequest: Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public let action: AuthAction
    public let url: URL
    public let body: Data
    public var description: String { "AuthRequest(\(action.rawValue), body: <redacted>)" }
    public var debugDescription: String { description }
}

public struct AuthResponse: Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public let status: Int
    public let url: URL
    public let body: Data
    public init(status: Int, url: URL, body: Data) { self.status = status; self.url = url; self.body = body }
    public var description: String { "AuthResponse(status: \(status), body: <redacted>)" }
    public var debugDescription: String { description }
}

public protocol AccountTransport: Sendable {
    func send(_ request: AuthRequest) async throws -> AuthResponse
}

/// Only the Keychain vault should persist this bundle. No password or email.
public struct AccountCredentials: Codable, Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    let origin: String
    let subject: String
    let accessToken: String
    let refreshToken: String?
    let accessExpiresAt: Date
    public var description: String { "AccountCredentials(<redacted>)" }
    public var debugDescription: String { description }
}

public protocol CredentialVault: Sendable {
    func load() throws -> AccountCredentials?
    func save(_ credentials: AccountCredentials) throws
    func clear() throws
}

public struct RuntimeAccountAuthorization: Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    public let subject: String
    public let accessToken: String
    /// Only checks the issuing account generation; never acquires credentials
    /// or evaluates token expiry when validating an already-returned response.
    public let isCurrent: @Sendable () async -> Bool
    public var description: String { "RuntimeAccountAuthorization(<redacted>)" }
    public var debugDescription: String { description }
}

public typealias RuntimeAuthorizationProvider = @Sendable () async throws -> RuntimeAccountAuthorization

struct TokenReply: Decodable {
    let accessToken: String
    let refreshToken: String
    let tokenType: String
    let expiresIn: Int
    let user: User?
    struct User: Decodable { let sub: String; let email: String? }
    enum CodingKeys: String, CodingKey {
        case accessToken = "access_token", refreshToken = "refresh_token"
        case tokenType = "token_type", expiresIn = "expires_in", user
    }
}

struct AccessClaims: Decodable {
    let sub: String
    let exp: Double
    let type: String
    static func read(_ token: String) throws -> AccessClaims {
        let pieces = token.split(separator: ".", omittingEmptySubsequences: false)
        guard pieces.count == 3, pieces.allSatisfy({ !$0.isEmpty }), token.utf8.count <= 16384,
              token.allSatisfy({ $0.isASCII && !$0.isWhitespace && !$0.isNewline })
        else { throw AccountFailure.invalidResponse }
        var payload = String(pieces[1]).replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        payload += String(repeating: "=", count: (4 - payload.count % 4) % 4)
        guard let bytes = Data(base64Encoded: payload),
              let claims = try? JSONDecoder().decode(AccessClaims.self, from: bytes),
              !claims.sub.isEmpty, claims.type == "access", claims.exp.isFinite
        else { throw AccountFailure.invalidResponse }
        return claims
    }
}
