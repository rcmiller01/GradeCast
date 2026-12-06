import Foundation
import Security

/// Construction does not read or mutate Keychain. Unit tests inject a memory
/// vault instead. Keep one AccountSession owner per origin in the host process.
public final class KeychainCredentialVault: CredentialVault, @unchecked Sendable {
    private let origin: AccountOrigin
    public init(origin: AccountOrigin) { self.origin = origin }

    private var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: "org.comicgrader.native-account.v1",
         kSecAttrAccount as String: origin.identifier,
         kSecAttrSynchronizable as String: false,
         kSecUseDataProtectionKeychain as String: true]
    }

    public func load() throws -> AccountCredentials? {
        var lookup = query
        lookup[kSecReturnData as String] = true
        lookup[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(lookup as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = result as? Data,
              let credentials = try? JSONDecoder().decode(AccountCredentials.self, from: data),
              credentials.origin == origin.identifier
        else { throw AccountFailure.secureStorageUnavailable }
        return credentials
    }

    public func save(_ credentials: AccountCredentials) throws {
        guard credentials.origin == origin.identifier else { throw AccountFailure.untrustedOrigin }
        let data = try JSONEncoder().encode(credentials)
        let attributes: [String: Any] = [kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
        var status = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            var insert = query
            attributes.forEach { insert[$0.key] = $0.value }
            status = SecItemAdd(insert as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw AccountFailure.secureStorageUnavailable }
    }

    public func clear() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound
        else { throw AccountFailure.secureStorageUnavailable }
    }
}
