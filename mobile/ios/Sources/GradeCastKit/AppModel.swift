import Foundation
import SuppliedPhotoAccount
import SuppliedPhotoUpload

/// The app's account state (alpha plan M5.1). The tokens live in the Keychain through `AccountSession`; the
/// screens read `phase`, `notice` (shown on the sign-in screen until the next action) and `accountError`
/// (shown on the account screen).
@MainActor
public final class AppModel: ObservableObject {
    public enum Phase: Equatable, Sendable { case starting, signedOut, signedIn(subject: String) }

    nonisolated public static let signInRefusedMessage =
        "Sign-in was not accepted. Check the email and password. A new account must follow the emailed link before it can sign in."
    nonisolated public static let expiredMessage = "Your sign-in has expired. Sign in again."

    @Published public private(set) var phase: Phase = .starting
    @Published public var notice: String?
    @Published public var accountError: String?
    @Published public private(set) var busy = false
    @Published public private(set) var email: String?
    /// Open while a provider sign-in waits for the invite code and the terms (409 `signup_required`).
    @Published public private(set) var providerSignUp: ProviderSignUpPrompt?
    /// False for an account made with Apple or Google: deleting it asks to type DELETE, not a password.
    /// Taken as true until /api/auth/me says otherwise.
    @Published public private(set) var hasPassword = true

    public let config: ServerConfig
    public let account: AccountAPI
    public let http: any HTTPClient
    private let session: AccountSession
    private let owner: AccountOwner
    private let defaults: UserDefaults

    public init(config: ServerConfig, session: AccountSession, http: any HTTPClient, owner: AccountOwner,
                defaults: UserDefaults = .standard) {
        self.config = config
        self.session = session
        self.http = http
        self.owner = owner
        self.defaults = defaults
        account = AccountAPI(base: config.api, http: http)
    }

    public var subject: String? { if case .signedIn(let subject) = phase { return subject }; return nil }

    public func start() async {
        if let subject = await session.accountSubject {
            email = owner.email(for: subject)
            phase = .signedIn(subject: subject)
        } else {
            phase = .signedOut
        }
    }

    public func signIn(email typed: String, password: String) async {
        let email = typed.trimmingCharacters(in: .whitespacesAndNewlines)
        busy = true; notice = nil
        defer { busy = false }
        do {
            let subject = try await session.signIn(email: email, password: password, deviceID: deviceID)
            owner.signedIn(subject: subject, email: email)
            self.email = email
            accountError = nil
            hasPassword = true
            phase = .signedIn(subject: subject)
        } catch AccountFailure.authenticationRequired {
            notice = Self.signInRefusedMessage
            phase = .signedOut
        } catch {
            notice = (error as? LocalizedError)?.errorDescription ?? Self.signInRefusedMessage
            phase = .signedOut
        }
    }

    /// Signs in with Apple or Google (M5b contract). The answer is kept exactly as a password sign-in's. A 409
    /// `signup_required` opens `providerSignUp`; 401, 403 and the rest are shown in the server's words in `notice`.
    /// `signUp` goes with the first request when the person already gave the invite code and the terms.
    public func signIn(with credential: ProviderCredential, signUp: ProviderSignUp? = nil) async {
        busy = true; notice = nil
        defer { busy = false }
        if let error = await sendProvider(credential, signUp: signUp, email: nil) {
            providerSignUp = nil
            notice = error
        }
    }

    /// Sends the kept credential again with the invite code and the terms. A refusal keeps the step open with
    /// the server's words in its `error`.
    public func completeProviderSignUp(_ signUp: ProviderSignUp) async {
        guard let prompt = providerSignUp else { return }
        busy = true; notice = nil
        defer { busy = false }
        if let error = await sendProvider(prompt.credential, signUp: signUp, email: prompt.email) {
            if providerSignUp != nil { providerSignUp?.error = error } else { notice = error }
        }
    }

    public func cancelProviderSignUp() { providerSignUp = nil }

    /// Nil when signed in or when the sign-up step was opened; else the words to show.
    private func sendProvider(_ credential: ProviderCredential, signUp: ProviderSignUp?, email known: String?) async -> String? {
        let fallback = "Sign-in with \(credential.name) did not finish. Try again."
        do {
            let result = try await session.signIn(provider: credential.action,
                                                  json: ProviderSignIn.body(credential, deviceID: deviceID, signUp: signUp))
            let email = result.email ?? known
            owner.signedIn(subject: result.subject, email: email ?? "")
            self.email = email
            accountError = nil
            providerSignUp = nil
            hasPassword = true
            phase = .signedIn(subject: result.subject)
            return nil
        } catch let refusal as AccountRefusal {
            phase = .signedOut
            if refusal.status == 409, let required = ProviderSignIn.signupRequired(refusal.body) {
                providerSignUp = ProviderSignUpPrompt(
                    credential: credential, email: required.email ?? known,
                    message: required.message ?? "Enter your invite code and accept the terms to create your account.")
                return nil
            }
            if refusal.status == 404 { return "Sign-in with \(credential.name) is not available right now." }
            return Wire.serverWords(refusal.body) ?? fallback
        } catch {
            phase = .signedOut
            return (error as? LocalizedError)?.errorDescription ?? fallback
        }
    }

    /// Signs this phone out. The phone forgets its tokens first; the server is told when it can be reached.
    /// The phone's data stays (decision 18).
    public func signOut() async {
        busy = true
        defer { busy = false }
        _ = try? await session.signOut()
        if (try? await session.accountSubject) == nil { phase = .signedOut }
        notice = nil
    }

    /// Ends every sign-in of the account. The phone forgets its tokens only once the server agreed.
    public func signOutEverywhere() async {
        busy = true; accountError = nil
        defer { busy = false }
        do {
            let message = try await account.signOutEverywhere(bearer: try await bearer())
            try? await session.forgetLocally()
            phase = .signedOut
            notice = message
        } catch {
            accountError = Self.words(error)
        }
    }

    /// Asks the server whether the account has a password. Out of reach, what is known stays.
    public func loadAccountDetails() async {
        guard subject != nil, let profile = try? await account.me(bearer: try await bearer()) else { return }
        hasPassword = profile.hasPassword
    }

    /// Deletes the account with its password. Returns true when it is gone; a wrong password keeps everything.
    public func deleteAccount(password: String) async -> Bool {
        await deleteAccount { try await self.account.deleteAccount(bearer: $0, password: password) }
    }

    /// Deletes an account without a password once the person typed DELETE. Anything else keeps everything.
    public func deleteAccount(confirm: String) async -> Bool {
        await deleteAccount { try await self.account.deleteAccount(bearer: $0, confirm: confirm) }
    }

    private func deleteAccount(_ send: (String) async throws -> String) async -> Bool {
        busy = true; accountError = nil
        defer { busy = false }
        do {
            let message = try await send(try await bearer())
            try? await session.forgetLocally()
            owner.accountDeleted()
            email = nil
            hasPassword = true
            phase = .signedOut
            notice = message
            return true
        } catch {
            accountError = Self.words(error)
            return false
        }
    }

    /// A current access token for a signed-in call, refreshed when it has run out. When the sign-in is gone the
    /// app goes back to the sign-in screen and says why.
    public func bearer() async throws -> String {
        guard let subject else { throw APIRefusal(status: 401, message: Self.expiredMessage) }
        do {
            return try await session.authorization(for: subject).accessToken
        } catch let failure as AccountFailure where failure == .authenticationRequired || failure == .accountChanged {
            phase = .signedOut
            notice = Self.expiredMessage
            throw APIRefusal(status: 401, message: Self.expiredMessage)
        } catch let failure as AccountFailure {
            throw APIRefusal(status: nil, message: failure.localizedDescription)
        }
    }

    /// The capture archive, results, History and collection calls, each with a current token.
    public var captureAPI: CaptureAPI {
        CaptureAPI(base: config.api, http: http, bearer: { [weak self] in
            guard let self else { throw APIRefusal(status: 401, message: Self.expiredMessage) }
            return try await self.bearer()
        })
    }

    /// The upload module's credential for one request: the signed-in account, a current token, and a check
    /// that the same sign-in is still current when the answer comes back.
    public func uploadAuthorization() async throws -> UploadAuthorization {
        guard let subject else { throw UploadFailure.authenticationRequired }
        do {
            let auth = try await session.authorization(for: subject)
            return UploadAuthorization(accountID: subject, bearerToken: auth.accessToken, isCurrent: auth.isCurrent)
        } catch AccountFailure.accountChanged {
            throw UploadFailure.accountChanged
        } catch {
            phase = .signedOut
            notice = Self.expiredMessage
            throw UploadFailure.authenticationRequired
        }
    }

    /// One id per install, sent with sign-in so the server can list this phone among the account's sign-ins.
    private var deviceID: String {
        let key = "gradecast.device_id"
        if let id = defaults.string(forKey: key) { return id }
        let id = "ios-" + UUID().uuidString.lowercased()
        defaults.set(id, forKey: key)
        return id
    }

    static func words(_ error: Error) -> String {
        (error as? APIRefusal)?.message ?? (error as? LocalizedError)?.errorDescription ?? "Something went wrong. Try again."
    }
}
