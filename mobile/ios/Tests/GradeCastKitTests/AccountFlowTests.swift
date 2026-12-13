import Foundation
import XCTest
@testable import GradeCastKit
@testable import SuppliedPhotoAccount

/// Alpha plan M5.1: sign-in, sign-up with a code, sign-out, sign-out everywhere and account deletion, against
/// the same routes the web and Android call (`impressable-node/app/api/auth.py`).
final class AccountAPITests: XCTestCase {
    func testAnOpenReviewHasOnlyAPreviousGrade() throws {
        let json = #"{"id":"comic","grade":null,"previous_grade":6.5}"#
        let item = try JSONDecoder().decode(GradeCastKit.CollectionItem.self, from: Data(json.utf8))
        XCTAssertNil(item.grade)
        XCTAssertEqual(item.previousGrade, 6.5)
    }

    func testRegisterSendsTheCodeAndConsentVersionsAndReturnsTheServerWords() async throws {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/register", status: 201,
                    json: ["verification_required": true, "message": "Account created. Follow the link we emailed you, then sign in."])
        let api = AccountAPI(base: apiBase, http: http)
        let message = try await api.register(email: " new@example.invalid ", password: "Password1", code: " ABC ",
                                             consent: SignUpConsent(termsVersion: "t1", privacyVersion: "p1", trainingOptIn: false))
        XCTAssertEqual(message, "Account created. Follow the link we emailed you, then sign in.")
        let body = try XCTUnwrap(http.last("/api/auth/register")?.body)
        XCTAssertEqual(body["email"] as? String, "new@example.invalid")
        XCTAssertEqual(body["invite_code"] as? String, "ABC")
        XCTAssertEqual(body["accepted_terms_version"] as? String, "t1")
        XCTAssertEqual(body["accepted_privacy_version"] as? String, "p1")
        XCTAssertEqual(body["training_opt_in"] as? Bool, false)
    }

    /// The live API has sign-up switched off (AUTH_REGISTRATION_ENABLED): register answers a bare 404.
    func testRegisterWhenSignUpIsSwitchedOffSaysSoInPlainWords() async {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/register", status: 404, json: ["detail": "Not found"])
        let api = AccountAPI(base: apiBase, http: http)
        do {
            _ = try await api.register(email: "a@example.invalid", password: "Password1", code: "X",
                                       consent: SignUpConsent(termsVersion: "t", privacyVersion: "p", trainingOptIn: false))
            XCTFail("expected a refusal")
        } catch let refusal as APIRefusal {
            XCTAssertEqual(refusal.message, AccountAPI.signUpClosedMessage)
        } catch { XCTFail("\(error)") }
    }

    func testSignUpIsClosedWhileTheLegalDocumentsAreDrafts() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/api/auth/legal", json: ["ready": false, "documents": [
            ["name": "terms", "title": "Terms of Use", "version": "d1", "status": "draft"],
            ["name": "privacy", "title": "Privacy Notice", "version": "d4", "status": "draft"]]])
        let legal = try await AccountAPI(base: apiBase, http: http).legal()
        XCTAssertFalse(legal.signUpOpen)
        XCTAssertEqual(legal.document(named: "terms")?.title, "Terms of Use")
    }

    func testSignUpIsOpenOnlyWithBothDocumentsReady() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/api/auth/legal", json: ["ready": true, "documents": [
            ["name": "terms", "title": "Terms of Use", "version": "1", "status": "final"]]])
        let legal = try await AccountAPI(base: apiBase, http: http).legal()
        XCTAssertFalse(legal.signUpOpen, "the privacy notice is missing")
    }

    func testDeleteAccountSendsThePasswordWithTheBearerAndAWrongPasswordIsShownInTheServerWords() async {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/delete-account", status: 401,
                    json: ["detail": ["code": "wrong_password", "message": "That password is not right."]])
        let api = AccountAPI(base: apiBase, http: http)
        do {
            _ = try await api.deleteAccount(bearer: "tok", password: "secret-pass")
            XCTFail("expected a refusal")
        } catch let refusal as APIRefusal {
            XCTAssertEqual(refusal.message, "That password is not right.")
            XCTAssertEqual(refusal.status, 401)
        } catch { XCTFail("\(error)") }
        let sent = http.last("/api/auth/delete-account")
        XCTAssertEqual(sent?.headers["Authorization"], "Bearer tok")
        XCTAssertEqual(sent?.body?["password"] as? String, "secret-pass")
    }

    /// M5b: an account made with Apple or Google has no password. /api/auth/me says so with `has_password`.
    func testMeSaysWhetherTheAccountHasAPasswordAndAnAbsentFieldMeansItHasOne() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/api/auth/me", json: ["sub": "owner-A", "email": "a@example.invalid", "has_password": false])
        let api = AccountAPI(base: apiBase, http: http)
        let without = try await api.me(bearer: "tok")
        XCTAssertFalse(without.hasPassword)
        XCTAssertEqual(without.email, "a@example.invalid")
        XCTAssertEqual(http.last("/api/auth/me")?.headers["Authorization"], "Bearer tok")
        http.answer("GET", "/api/auth/me", json: ["sub": "owner-A", "email": "a@example.invalid"])
        let older = try await api.me(bearer: "tok")
        XCTAssertTrue(older.hasPassword, "a server without the field only has password accounts")
        http.answer("GET", "/api/auth/me", json: ["sub": "owner-A", "has_password": true])
        let with = try await api.me(bearer: "tok")
        XCTAssertTrue(with.hasPassword)
    }

    func testDeleteAccountWithoutAPasswordSendsConfirmDeleteAndNoPassword() async throws {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/delete-account", json: ["message": "Your account and everything in it have been deleted."])
        let api = AccountAPI(base: apiBase, http: http)
        let message = try await api.deleteAccount(bearer: "tok", confirm: "DELETE")
        XCTAssertEqual(message, "Your account and everything in it have been deleted.")
        let sent = http.last("/api/auth/delete-account")
        XCTAssertEqual(sent?.headers["Authorization"], "Bearer tok")
        XCTAssertEqual(sent?.body?["confirm"] as? String, "DELETE")
        XCTAssertNil(sent?.body?["password"])
    }

    func testDeleteAccountWithAPasswordSendsOnlyThePassword() async throws {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/delete-account", json: ["message": "Deleted."])
        _ = try await AccountAPI(base: apiBase, http: http).deleteAccount(bearer: "tok", password: "secret-pass")
        let body = try XCTUnwrap(http.last("/api/auth/delete-account")?.body)
        XCTAssertEqual(body["password"] as? String, "secret-pass")
        XCTAssertNil(body["confirm"])
    }

    func testDeleteAccountWithoutTypingDeleteShowsTheServerWords() async {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/delete-account", status: 400, json: ["detail": "Type DELETE to confirm."])
        do {
            _ = try await AccountAPI(base: apiBase, http: http).deleteAccount(bearer: "tok", confirm: "delete")
            XCTFail("expected a refusal")
        } catch let refusal as APIRefusal {
            XCTAssertEqual(refusal.message, "Type DELETE to confirm.")
            XCTAssertEqual(refusal.status, 400)
        } catch { XCTFail("\(error)") }
    }

    func testAPydanticErrorListIsNotShownRaw() async {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/password-reset/request", status: 422,
                    json: ["detail": [["type": "value_error", "msg": "value is not a valid email address"]]])
        do {
            _ = try await AccountAPI(base: apiBase, http: http).requestPasswordReset(email: "nope")
            XCTFail("expected a refusal")
        } catch let refusal as APIRefusal {
            XCTAssertEqual(refusal.message, "The reset link was not sent.")
        } catch { XCTFail("\(error)") }
    }

    func testOfflineSaysToCheckTheConnection() async {
        let http = FakeHTTP()
        http.offline = true
        do {
            _ = try await AccountAPI(base: apiBase, http: http).resendVerification(email: "a@example.invalid")
            XCTFail("expected a refusal")
        } catch let refusal as APIRefusal {
            XCTAssertEqual(refusal.message, "The link was not sent again. Check the connection and try again.")
            XCTAssertNil(refusal.status)
        } catch { XCTFail("\(error)") }
    }

    func testSupportEmailIsNilWhenBlankOrUnreachable() async {
        let http = FakeHTTP()
        http.answer("GET", "/api/auth/status", json: ["support_email": "  "])
        let blank = await AccountAPI(base: apiBase, http: http).supportEmail()
        XCTAssertNil(blank)
        http.answer("GET", "/api/auth/status", json: ["support_email": "help@example.invalid"])
        let set = await AccountAPI(base: apiBase, http: http).supportEmail()
        XCTAssertEqual(set, "help@example.invalid")
    }
}

final class AccountOwnerTests: XCTestCase {
    /// Robert, 13 Nov (decision 18): sign-out keeps the phone's data; a different account signing in clears it.
    func testADifferentAccountSigningInClearsThePreviousAccountsData() {
        let defaults = scratchDefaults()
        var cleared = 0
        let owner = AccountOwner(defaults: defaults, clearLocalData: { cleared += 1 })
        owner.signedIn(subject: "owner-A", email: "a@example.invalid")
        XCTAssertEqual(cleared, 0, "the first account on a phone clears nothing")
        owner.signedIn(subject: "owner-A", email: "a@example.invalid")
        XCTAssertEqual(cleared, 0, "the same account again clears nothing")
        owner.signedIn(subject: "owner-B", email: "b@example.invalid")
        XCTAssertEqual(cleared, 1)
        XCTAssertEqual(owner.email(for: "owner-B"), "b@example.invalid")
    }

    func testDeletionForgetsTheOwnerAndClearsData() {
        let defaults = scratchDefaults()
        var cleared = 0
        let owner = AccountOwner(defaults: defaults, clearLocalData: { cleared += 1 })
        owner.signedIn(subject: "owner-A", email: "a@example.invalid")
        owner.accountDeleted()
        XCTAssertEqual(cleared, 1)
        XCTAssertNil(owner.email(for: "owner-A"))
    }
}

@MainActor
final class AppModelTests: XCTestCase {
    private func model(vault: MemoryVault, auth: FakeAuthTransport, http: FakeHTTP,
                       defaults: UserDefaults = scratchDefaults(), cleared: @escaping () -> Void = {}) throws -> AppModel {
        let session = try AccountSession(origin: origin(), vault: vault, transport: auth)
        return AppModel(config: ServerConfig(api: apiBase, web: webBase), session: session, http: http,
                        owner: AccountOwner(defaults: defaults, clearLocalData: cleared))
    }

    func testStartsSignedInFromTheKeychainAndSignedOutWithout() async throws {
        let signedIn = try model(vault: MemoryVault(storedCredentials()), auth: FakeAuthTransport(), http: FakeHTTP())
        await signedIn.start()
        XCTAssertEqual(signedIn.phase, .signedIn(subject: "owner-A"))
        let signedOut = try model(vault: MemoryVault(), auth: FakeAuthTransport(), http: FakeHTTP())
        await signedOut.start()
        XCTAssertEqual(signedOut.phase, .signedOut)
    }

    func testSignInStoresTheAccountAndAWrongPasswordSaysSo() async throws {
        let auth = FakeAuthTransport()
        let vault = MemoryVault()
        let app = try model(vault: vault, auth: auth, http: FakeHTTP())
        await app.start()
        auth.replies[.login] = (401, ["detail": "Invalid email or password"])
        await app.signIn(email: "owner@example.invalid", password: "wrong")
        XCTAssertEqual(app.phase, .signedOut)
        XCTAssertEqual(app.notice, AppModel.signInRefusedMessage)
        auth.replies[.login] = (200, loginReply("owner-A"))
        await app.signIn(email: " owner@example.invalid ", password: "right")
        XCTAssertEqual(app.phase, .signedIn(subject: "owner-A"))
        XCTAssertEqual(app.email, "owner@example.invalid")
        XCTAssertNotNil(try vault.load())
        XCTAssertNil(app.notice)
    }

    func testSignOutForgetsTheTokensAndTellsTheServer() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.logout] = (200, ["message": "ok"])
        let vault = MemoryVault(storedCredentials())
        var cleared = 0
        let app = try model(vault: vault, auth: auth, http: FakeHTTP(), cleared: { cleared += 1 })
        await app.start()
        await app.signOut()
        XCTAssertEqual(app.phase, .signedOut)
        XCTAssertNil(try vault.load())
        XCTAssertEqual(auth.actions, [.logout])
        XCTAssertEqual(cleared, 0, "sign-out keeps the phone's data")
    }

    func testSignOutStillSignsOutWhenTheServerIsOutOfReach() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.logout] = (503, [:])
        let vault = MemoryVault(storedCredentials())
        let app = try model(vault: vault, auth: auth, http: FakeHTTP())
        await app.start()
        await app.signOut()
        XCTAssertEqual(app.phase, .signedOut)
        XCTAssertNil(try vault.load())
    }

    func testDeleteAccountWithTheRightPasswordSignsOutClearsDataAndSaysSo() async throws {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/delete-account", json: ["message": "Your account and everything in it have been deleted."])
        let auth = FakeAuthTransport()
        let vault = MemoryVault(storedCredentials())
        var cleared = 0
        let app = try model(vault: vault, auth: auth, http: http, cleared: { cleared += 1 })
        await app.start()
        let ok = await app.deleteAccount(password: "right")
        XCTAssertTrue(ok)
        XCTAssertEqual(app.phase, .signedOut)
        XCTAssertEqual(app.notice, "Your account and everything in it have been deleted.")
        XCTAssertNil(try vault.load())
        XCTAssertEqual(cleared, 1)
        XCTAssertTrue(http.last("/api/auth/delete-account")?.headers["Authorization"]?.hasPrefix("Bearer synthetic.") == true)
        XCTAssertTrue(auth.actions.isEmpty, "a deleted account has no sign-in left to revoke")
    }

    func testDeleteAccountWithAWrongPasswordKeepsTheAccountAndTheSignIn() async throws {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/delete-account", status: 401,
                    json: ["detail": ["code": "wrong_password", "message": "That password is not right."]])
        let vault = MemoryVault(storedCredentials())
        let app = try model(vault: vault, auth: FakeAuthTransport(), http: http)
        await app.start()
        let ok = await app.deleteAccount(password: "wrong")
        XCTAssertFalse(ok)
        XCTAssertEqual(app.phase, .signedIn(subject: "owner-A"))
        XCTAssertEqual(app.accountError, "That password is not right.")
        XCTAssertNotNil(try vault.load())
    }

    func testTheAccountIsTakenToHaveAPasswordUntilMeSaysOtherwise() async throws {
        let http = FakeHTTP()
        let app = try model(vault: MemoryVault(storedCredentials()), auth: FakeAuthTransport(), http: http)
        await app.start()
        XCTAssertTrue(app.hasPassword)
        http.answer("GET", "/api/auth/me", status: 503, json: ["detail": "busy"])
        await app.loadAccountDetails()
        XCTAssertTrue(app.hasPassword, "out of reach, the password screen stays")
        http.answer("GET", "/api/auth/me", json: ["sub": "owner-A", "email": "a@example.invalid", "has_password": false])
        await app.loadAccountDetails()
        XCTAssertFalse(app.hasPassword)
    }

    func testDeleteAccountWithoutAPasswordSignsOutClearsDataAndSaysSo() async throws {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/delete-account", json: ["message": "Your account and everything in it have been deleted."])
        let vault = MemoryVault(storedCredentials())
        var cleared = 0
        let app = try model(vault: vault, auth: FakeAuthTransport(), http: http, cleared: { cleared += 1 })
        await app.start()
        let ok = await app.deleteAccount(confirm: "DELETE")
        XCTAssertTrue(ok)
        XCTAssertEqual(app.phase, .signedOut)
        XCTAssertEqual(app.notice, "Your account and everything in it have been deleted.")
        XCTAssertNil(try vault.load())
        XCTAssertEqual(cleared, 1)
        XCTAssertEqual(http.last("/api/auth/delete-account")?.body?["confirm"] as? String, "DELETE")
    }

    func testDeleteAccountWithoutTypingDeleteKeepsTheAccountAndShowsTheServerWords() async throws {
        let http = FakeHTTP()
        http.answer("POST", "/api/auth/delete-account", status: 400, json: ["detail": "Type DELETE to confirm."])
        let vault = MemoryVault(storedCredentials())
        let app = try model(vault: vault, auth: FakeAuthTransport(), http: http)
        await app.start()
        let ok = await app.deleteAccount(confirm: "delete")
        XCTAssertFalse(ok)
        XCTAssertEqual(app.phase, .signedIn(subject: "owner-A"))
        XCTAssertEqual(app.accountError, "Type DELETE to confirm.")
        XCTAssertNotNil(try vault.load())
    }

    func testSignOutEverywhereForgetsTheTokensOnlyOnceTheServerAgreed() async throws {
        let http = FakeHTTP()
        let vault = MemoryVault(storedCredentials())
        let app = try model(vault: vault, auth: FakeAuthTransport(), http: http)
        await app.start()
        http.answer("POST", "/api/auth/logout-all", status: 503, json: ["detail": "busy"])
        await app.signOutEverywhere()
        XCTAssertEqual(app.phase, .signedIn(subject: "owner-A"))
        XCTAssertEqual(app.accountError, "busy")
        http.answer("POST", "/api/auth/logout-all", json: ["message": "Signed out on every device."])
        await app.signOutEverywhere()
        XCTAssertEqual(app.phase, .signedOut)
        XCTAssertEqual(app.notice, "Signed out on every device.")
        XCTAssertNil(try vault.load())
    }
}

final class AccountSessionForgetTests: XCTestCase {
    func testForgetLocallyClearsTheVaultWithoutCallingTheServer() async throws {
        let vault = MemoryVault(storedCredentials())
        let auth = FakeAuthTransport()
        let session = try AccountSession(origin: origin(), vault: vault, transport: auth)
        try await session.forgetLocally()
        XCTAssertNil(try vault.load())
        let subject = await session.accountSubject
        XCTAssertNil(subject)
        XCTAssertTrue(auth.actions.isEmpty)
    }
}
