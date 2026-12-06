import Foundation

/// What a person agreed to at sign-up: the versions of the two documents in force, and the training choice.
public struct SignUpConsent: Sendable, Equatable {
    public let termsVersion: String
    public let privacyVersion: String
    public let trainingOptIn: Bool
    public init(termsVersion: String, privacyVersion: String, trainingOptIn: Bool) {
        self.termsVersion = termsVersion; self.privacyVersion = privacyVersion; self.trainingOptIn = trainingOptIn
    }
}

public struct LegalDocument: Decodable, Sendable, Hashable, Identifiable {
    public let name: String
    public let title: String
    public let version: String
    public var id: String { name }
}

/// The Terms of Use and the Privacy Notice in force (GET /api/auth/legal). While either is a draft sign-up is not open.
public struct LegalDocuments: Decodable, Sendable, Equatable {
    public let ready: Bool
    public let documents: [LegalDocument]
    public func document(named name: String) -> LegalDocument? { documents.first { $0.name == name } }
    public var signUpOpen: Bool { ready && document(named: "terms") != nil && document(named: "privacy") != nil }

    enum CodingKeys: String, CodingKey { case ready, documents }
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ready = try c.decodeIfPresent(Bool.self, forKey: .ready) ?? false
        documents = try c.decodeIfPresent([LegalDocument].self, forKey: .documents) ?? []
    }
}

public struct LegalDocumentText: Decodable, Sendable, Equatable {
    public let title: String
    public let text: String
}

/// The signed-in account (GET /api/auth/me). `hasPassword` is false for an account made with Apple or Google
/// (M5b); a server that does not send the field only has password accounts.
public struct AccountProfile: Decodable, Sendable, Equatable {
    public let email: String?
    public let hasPassword: Bool

    enum CodingKeys: String, CodingKey { case email, hasPassword = "has_password" }
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        email = try c.decodeIfPresent(String.self, forKey: .email)
        hasPassword = try c.decodeIfPresent(Bool.self, forKey: .hasPassword) ?? true
    }
}

/// The account calls besides sign-in itself (alpha plan M5.1), against the routes the web and Android use
/// (`impressable-node/app/api/auth.py`). Sign-in, refresh and sign-out go through `AccountSession`.
public struct AccountAPI: Sendable {
    /// The live API answers a bare 404 to sign-up while `AUTH_REGISTRATION_ENABLED` is off.
    public static let signUpClosedMessage = "Sign-up is not open yet. Ask for an invite when it opens."

    private let base: URL
    private let http: any HTTPClient
    public init(base: URL, http: any HTTPClient) { self.base = base; self.http = http }

    public func legal() async throws -> LegalDocuments {
        let fallback = "The terms could not be loaded."
        let data = try await Wire.call(http, try Wire.request(base, "api/auth/legal"), fallback: fallback)
        return try Wire.decode(LegalDocuments.self, data, fallback: fallback)
    }

    public func legalDocument(_ name: String) async throws -> LegalDocumentText {
        let fallback = "The document could not be loaded."
        let data = try await Wire.call(http, try Wire.request(base, "api/auth/legal/\(name)"), fallback: fallback)
        return try Wire.decode(LegalDocumentText.self, data, fallback: fallback)
    }

    /// Where to write for help, shown on the sign-in screen as on the web; nil when none is set or out of reach.
    public func supportEmail() async -> String? { await status().supportEmail }

    /// GET /api/auth/status: the help address and which sign-in providers are on. Out of reach, neither is offered.
    public func status() async -> AuthStatus {
        struct Status: Decodable { let support_email: String?; let providers: AuthProviders? }
        guard let data = try? await Wire.call(http, try Wire.request(base, "api/auth/status"), fallback: ""),
              let status = try? JSONDecoder().decode(Status.self, from: data) else { return .unknown }
        let email = status.support_email?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return AuthStatus(supportEmail: email.isEmpty ? nil : email, providers: status.providers ?? .none)
    }

    /// Creates an account with an invite code. It gives no tokens: the server emails a link that is followed on
    /// the web, then the person signs in. Returns the server's message.
    public func register(email: String, password: String, code: String, consent: SignUpConsent) async throws -> String {
        let fallback = "The account was not created."
        let request = try Wire.request(base, "api/auth/register", method: "POST", json: [
            "email": email.trimmingCharacters(in: .whitespacesAndNewlines), "password": password,
            "invite_code": code.trimmingCharacters(in: .whitespacesAndNewlines),
            "accepted_terms_version": consent.termsVersion, "accepted_privacy_version": consent.privacyVersion,
            "training_opt_in": consent.trainingOptIn])
        let data = try await Wire.call(http, request, fallback: fallback, statusMessages: [404: Self.signUpClosedMessage])
        return message(data) ?? "Account created. Follow the link we emailed you, then sign in."
    }

    public func requestPasswordReset(email: String) async throws -> String {
        try await emailCall("api/auth/password-reset/request", email, fallback: "The reset link was not sent.")
    }

    public func resendVerification(email: String) async throws -> String {
        try await emailCall("api/auth/resend-verification", email, fallback: "The link was not sent again.")
    }

    /// Ends every sign-in of the account, this phone's included.
    public func signOutEverywhere(bearer: String) async throws -> String {
        let data = try await Wire.call(http, try Wire.request(base, "api/auth/logout-all", method: "POST", bearer: bearer),
                                       fallback: "Could not sign out everywhere.")
        return message(data) ?? "Signed out everywhere."
    }

    /// GET /api/auth/me: who is signed in, and whether the account has a password.
    public func me(bearer: String) async throws -> AccountProfile {
        let fallback = "The account could not be loaded."
        let data = try await Wire.call(http, try Wire.request(base, "api/auth/me", bearer: bearer), fallback: fallback)
        return try Wire.decode(AccountProfile.self, data, fallback: fallback)
    }

    /// Deletes the account and everything in it. A wrong password keeps both (401, "That password is not right.").
    public func deleteAccount(bearer: String, password: String) async throws -> String {
        try await deleteAccount(bearer: bearer, json: ["password": password])
    }

    /// Deletes an account that has no password (made with Apple or Google): the person types DELETE.
    /// Anything else keeps the account (400, "Type DELETE to confirm.").
    public func deleteAccount(bearer: String, confirm: String) async throws -> String {
        try await deleteAccount(bearer: bearer, json: ["confirm": confirm])
    }

    private func deleteAccount(bearer: String, json: [String: Any]) async throws -> String {
        let request = try Wire.request(base, "api/auth/delete-account", method: "POST", bearer: bearer, json: json)
        let data = try await Wire.call(http, request, fallback: "The account was not deleted.")
        return message(data) ?? "Your account and everything in it have been deleted."
    }

    private func emailCall(_ path: String, _ email: String, fallback: String) async throws -> String {
        let request = try Wire.request(base, path, method: "POST",
                                       json: ["email": email.trimmingCharacters(in: .whitespacesAndNewlines)])
        return message(try await Wire.call(http, request, fallback: fallback)) ?? "Done."
    }

    private func message(_ data: Data) -> String? {
        ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any])?["message"] as? String
    }
}

/// The served legal documents are Markdown. Read into headings, list items and paragraphs, so the app shows them
/// as a document, never with their marks (seen 15 Nov). Inline marks (**bold**) stay for the view to render.
public enum LegalText {
    public enum Block: Equatable, Sendable {
        case heading(level: Int, text: String)
        case paragraph(String)
        case item(String)
    }

    public static func blocks(_ text: String) -> [Block] {
        var blocks: [Block] = []
        var paragraph: [String] = []
        func flush() {
            if !paragraph.isEmpty { blocks.append(.paragraph(paragraph.joined(separator: " "))); paragraph = [] }
        }
        for raw in text.components(separatedBy: .newlines) {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.isEmpty { flush(); continue }
            if line.hasPrefix("#") {
                flush()
                let level = line.prefix { $0 == "#" }.count
                blocks.append(.heading(level: level, text: line.dropFirst(level).trimmingCharacters(in: .whitespaces)))
            } else if line.hasPrefix("- ") || line.hasPrefix("* ") {
                flush()
                blocks.append(.item(String(line.dropFirst(2)).trimmingCharacters(in: .whitespaces)))
            } else {
                paragraph.append(line)
            }
        }
        flush()
        return blocks
    }
}
