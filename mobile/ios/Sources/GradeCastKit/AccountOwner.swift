import Foundation

/// Which account this phone's local data belongs to (Robert, 13 Nov, decision 18): sign-out keeps the phone's
/// data, account deletion clears it, and a different account signing in clears the previous one's data so two
/// accounts never mix. The account's email is kept beside it for display only; the tokens live in the Keychain.
public final class AccountOwner: @unchecked Sendable {
    private let defaults: UserDefaults
    private let clearLocalData: () -> Void
    private static let subjectKey = "gradecast.account_owner.subject"
    private static let emailKey = "gradecast.account_owner.email"

    public init(defaults: UserDefaults = .standard, clearLocalData: @escaping () -> Void) {
        self.defaults = defaults
        self.clearLocalData = clearLocalData
    }

    public func signedIn(subject: String, email: String) {
        if let previous = defaults.string(forKey: Self.subjectKey), previous != subject { clearLocalData() }
        defaults.set(subject, forKey: Self.subjectKey)
        defaults.set(email, forKey: Self.emailKey)
    }

    public func email(for subject: String) -> String? {
        guard defaults.string(forKey: Self.subjectKey) == subject,
              let email = defaults.string(forKey: Self.emailKey), !email.isEmpty else { return nil }
        return email
    }

    public func accountDeleted() {
        clearLocalData()
        defaults.removeObject(forKey: Self.subjectKey)
        defaults.removeObject(forKey: Self.emailKey)
    }
}
