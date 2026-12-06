import CryptoKit
import Foundation
import Security
import SuppliedPhotoAccount

/// Which sign-in providers the server offers (`providers` in GET /api/auth/status, M5b contract). The client ids
/// are served, never compiled in. A provider that is absent, or has no `enabled`, is off.
public struct AuthProviders: Decodable, Sendable, Equatable {
    public struct Google: Decodable, Sendable, Equatable {
        public let enabled: Bool
        public let clientID: String?
        enum CodingKeys: String, CodingKey { case enabled, clientID = "client_id" }
        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? false
            clientID = try? c.decodeIfPresent(String.self, forKey: .clientID)
        }
    }

    public struct Apple: Decodable, Sendable, Equatable {
        public let enabled: Bool
        public let servicesID: String?
        public let redirectURI: String?
        enum CodingKeys: String, CodingKey { case enabled, servicesID = "services_id", redirectURI = "redirect_uri" }
        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? false
            servicesID = try? c.decodeIfPresent(String.self, forKey: .servicesID)
            redirectURI = try? c.decodeIfPresent(String.self, forKey: .redirectURI)
        }
    }

    public let google: Google?
    public let apple: Apple?
    public var googleEnabled: Bool { google?.enabled == true }
    public var appleEnabled: Bool { apple?.enabled == true }

    public static let none = AuthProviders(google: nil, apple: nil)
    init(google: Google?, apple: Apple?) { self.google = google; self.apple = apple }

    enum CodingKeys: String, CodingKey { case google, apple }
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        google = try? c.decodeIfPresent(Google.self, forKey: .google)
        apple = try? c.decodeIfPresent(Apple.self, forKey: .apple)
    }
}

/// GET /api/auth/status as the sign-in screen reads it.
public struct AuthStatus: Sendable, Equatable {
    public let supportEmail: String?
    public let providers: AuthProviders
    public static let unknown = AuthStatus(supportEmail: nil, providers: .none)
}

/// What a provider gave the app to sign in with: Apple's identity token and the raw nonce it was asked with, or
/// the hand-off's one-time code and the verifier whose challenge the page was opened with (Google).
public enum ProviderCredential: Sendable, Equatable {
    case apple(identityToken: String, authorizationCode: String, rawNonce: String, givenName: String?, familyName: String?)
    case google(code: String, verifier: String)

    var action: AuthAction {
        switch self {
        case .apple: return .providerApple
        case .google: return .providerRedeem
        }
    }

    var name: String {
        switch self {
        case .apple: return "Apple"
        case .google: return "Google"
        }
    }
}

/// The sign-up step's answers, sent with the same credential after a 409 `signup_required`.
public struct ProviderSignUp: Sendable, Equatable {
    public let inviteCode: String
    public let consent: SignUpConsent
    public init(inviteCode: String, consent: SignUpConsent) { self.inviteCode = inviteCode; self.consent = consent }
}

/// The server wants an invite code and the terms before it creates the account (409 `signup_required`). The
/// credential is kept to send again: Apple's token stays valid for minutes, and a 409 does not use up a code.
public struct ProviderSignUpPrompt: Sendable, Equatable, Identifiable {
    public let credential: ProviderCredential
    public let email: String?
    public let message: String
    public var error: String?
    public let id = UUID()
    public var providerName: String { credential.name }
}

/// The pieces of the M5b contract the app computes: nonces, the hand-off challenge, its address and its return.
public enum ProviderSignIn {
    /// The app's return address scheme (`com.comicgrader.gradecast://signin?code=...`).
    public static let callbackScheme = "com.comicgrader.gradecast"
    static let callbackHost = "signin"

    /// A random raw nonce for Sign in with Apple; Apple is given its SHA-256 hex, the server the raw value.
    public static func randomNonce() -> String { base64URL(randomBytes(32)) }

    public static func sha256Hex(_ text: String) -> String {
        SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    /// The hand-off verifier: 32 random bytes in base64url (43 characters).
    public static func randomVerifier() -> String { base64URL(randomBytes(32)) }

    /// `base64url(sha256(verifier))` without padding.
    public static func challenge(for verifier: String) -> String {
        base64URL(Data(SHA256.hash(data: Data(verifier.utf8))))
    }

    /// `<web>/auth/provider-handoff?provider=..&challenge=..&app=ios`
    public static func handoffURL(web: URL, provider: String, challenge: String) -> URL {
        var parts = URLComponents(url: web.appendingPathComponent("auth/provider-handoff"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [URLQueryItem(name: "provider", value: provider), URLQueryItem(name: "challenge", value: challenge),
                            URLQueryItem(name: "app", value: "ios")]
        return parts.url!
    }

    /// The one-time code from the app's return address, or nil when the address is not ours or carries none.
    public static func code(fromCallback url: URL) -> String? {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme?.lowercased() == callbackScheme, parts.host?.lowercased() == callbackHost,
              let code = parts.queryItems?.first(where: { $0.name == "code" })?.value, !code.isEmpty
        else { return nil }
        return code
    }

    /// Sign in with Apple's answer as the server wants it: the identity token as UTF-8, and the name, which Apple
    /// gives only on the first sign-in.
    public static func appleCredential(identityToken: Data?, authorizationCode: Data?, rawNonce: String, fullName: PersonNameComponents?) -> ProviderCredential? {
        guard let identityToken, let token = String(data: identityToken, encoding: .utf8), !token.isEmpty,
              let authorizationCode, let code = String(data: authorizationCode, encoding: .utf8), !code.isEmpty else { return nil }
        func clean(_ value: String?) -> String? {
            let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            return trimmed.isEmpty ? nil : trimmed
        }
        return .apple(identityToken: token, authorizationCode: code, rawNonce: rawNonce,
                      givenName: clean(fullName?.givenName), familyName: clean(fullName?.familyName))
    }

    static func body(_ credential: ProviderCredential, deviceID: String, signUp: ProviderSignUp?) -> [String: Any] {
        var body: [String: Any] = ["device_id": deviceID, "client_type": "ios"]
        switch credential {
        case let .apple(token, code, nonce, given, family):
            body["authorization_code"] = code
            body["id_token"] = token
            body["nonce"] = nonce
            if let given { body["given_name"] = given }
            if let family { body["family_name"] = family }
        case let .google(code, verifier):
            body["code"] = code
            body["verifier"] = verifier
        }
        if let signUp {
            body["invite_code"] = signUp.inviteCode.trimmingCharacters(in: .whitespacesAndNewlines)
            body["accepted_terms_version"] = signUp.consent.termsVersion
            body["accepted_privacy_version"] = signUp.consent.privacyVersion
            body["training_opt_in"] = signUp.consent.trainingOptIn
        }
        return body
    }

    /// `{"detail": {"code": "signup_required", "message": ..., "email": ...}}`
    static func signupRequired(_ data: Data) -> (message: String?, email: String?)? {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let detail = object["detail"] as? [String: Any], detail["code"] as? String == "signup_required"
        else { return nil }
        let email = (detail["email"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        return (detail["message"] as? String, email?.isEmpty == false ? email : nil)
    }

    private static func randomBytes(_ count: Int) -> Data {
        var bytes = [UInt8](repeating: 0, count: count)
        if SecRandomCopyBytes(kSecRandomDefault, count, &bytes) != errSecSuccess {
            var generator = SystemRandomNumberGenerator()
            bytes = (0..<count).map { _ in UInt8.random(in: .min ... .max, using: &generator) }
        }
        return Data(bytes)
    }

    private static func base64URL(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
}
