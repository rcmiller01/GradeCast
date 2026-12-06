import Combine
import Foundation

/// Host may bind a SecureField to password. No view/account request is wired by
/// this module. Clearing Swift strings is not a guarantee of memory zeroization.
@MainActor
public final class AccountLoginForm: ObservableObject {
    @Published public var email = ""
    @Published public var password = ""
    @Published public private(set) var isSubmitting = false
    @Published public private(set) var errorMessage: String?
    public init() {}

    @discardableResult
    public func submit(to session: AccountSession) async -> String? {
        guard !isSubmitting else { return nil }
        isSubmitting = true
        var secret = password
        password = "" // Clear before any suspension, including failed sign-in.
        defer { secret = ""; isSubmitting = false }
        do {
            let subject = try await session.signIn(email: email, password: secret)
            errorMessage = nil
            return subject
        } catch {
            errorMessage = (error as? AccountFailure ?? .transportInterrupted).localizedDescription
            return nil
        }
    }
}
