import Foundation
import XCTest
@testable import GradeCastKit
@testable import SuppliedPhotoAccount

/// M5b (mobile/wire_contract_v1.md, "Routes the Android app calls"): Sign in with Apple natively, Google through the browser
/// hand-off, and the 409 `signup_required` step, against the contract the server builds to.
final class AuthStatusProvidersTests: XCTestCase {
    func testProvidersAreReadFromTheStatus() async {
        let http = FakeHTTP()
        http.answer("GET", "/api/auth/status", json: [
            "support_email": "help@example.invalid",
            "providers": [
                "google": ["enabled": true, "client_id": "web-client.apps.example.invalid"],
                "apple": ["enabled": true, "services_id": "org.example.web", "redirect_uri": "https://audit.example.invalid/auth/provider-return"],
            ]])
        let status = await AccountAPI(base: apiBase, http: http).status()
        XCTAssertTrue(status.providers.googleEnabled)
        XCTAssertTrue(status.providers.appleEnabled)
        XCTAssertEqual(status.providers.google?.clientID, "web-client.apps.example.invalid")
        XCTAssertEqual(status.providers.apple?.servicesID, "org.example.web")
        XCTAssertEqual(status.supportEmail, "help@example.invalid")
    }

    func testAnAbsentProvidersBlockMeansBothAreOff() async {
        let http = FakeHTTP()
        http.answer("GET", "/api/auth/status", json: ["support_email": "help@example.invalid"])
        let status = await AccountAPI(base: apiBase, http: http).status()
        XCTAssertFalse(status.providers.googleEnabled)
        XCTAssertFalse(status.providers.appleEnabled)
        XCTAssertEqual(status.supportEmail, "help@example.invalid")
    }

    func testAnAbsentOrDisabledProviderIsOff() async {
        let http = FakeHTTP()
        http.answer("GET", "/api/auth/status", json: ["providers": ["google": ["enabled": false, "client_id": NSNull()],
                                                                    "apple": [String: Any]()]])
        let status = await AccountAPI(base: apiBase, http: http).status()
        XCTAssertFalse(status.providers.googleEnabled)
        XCTAssertFalse(status.providers.appleEnabled, "no `enabled` is off")
        http.answer("GET", "/api/auth/status", json: ["providers": ["apple": ["enabled": true]]])
        let onlyApple = await AccountAPI(base: apiBase, http: http).status()
        XCTAssertTrue(onlyApple.providers.appleEnabled)
        XCTAssertFalse(onlyApple.providers.googleEnabled, "an absent provider is off")
    }

    func testAnUnreachableStatusOffersNeitherProvider() async {
        let http = FakeHTTP()
        http.offline = true
        let status = await AccountAPI(base: apiBase, http: http).status()
        XCTAssertFalse(status.providers.googleEnabled)
        XCTAssertFalse(status.providers.appleEnabled)
        XCTAssertNil(status.supportEmail)
    }
}

final class ProviderCryptoTests: XCTestCase {
    /// Apple's token carries sha256(raw nonce) in hex; the server compares against that.
    func testTheNonceIsHashedToLowercaseSHA256Hex() {
        XCTAssertEqual(ProviderSignIn.sha256Hex("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    }

    func testRawNoncesAreRandomAndURLSafe() {
        let a = ProviderSignIn.randomNonce(), b = ProviderSignIn.randomNonce()
        XCTAssertNotEqual(a, b)
        XCTAssertGreaterThanOrEqual(a.count, 43)
        XCTAssertTrue(a.allSatisfy { $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" })
    }

    /// RFC 7636 appendix B: the verifier and its S256 challenge.
    func testTheChallengeIsBase64URLSHA256OfTheVerifierWithoutPadding() {
        XCTAssertEqual(ProviderSignIn.challenge(for: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"),
                       "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
    }

    func testVerifiersAre32RandomBytesInBase64URL() {
        let a = ProviderSignIn.randomVerifier(), b = ProviderSignIn.randomVerifier()
        XCTAssertNotEqual(a, b)
        XCTAssertEqual(a.count, 43, "32 bytes base64url without padding")
        XCTAssertFalse(a.contains("=") || a.contains("+") || a.contains("/"))
    }

    func testTheHandOffAddressIsOnTheWebAppWithProviderChallengeAndApp() throws {
        let url = ProviderSignIn.handoffURL(web: URL(string: "https://audit.example.invalid")!, provider: "google",
                                            challenge: "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
        let parts = try XCTUnwrap(URLComponents(url: url, resolvingAgainstBaseURL: false))
        XCTAssertEqual(parts.scheme, "https")
        XCTAssertEqual(parts.host, "audit.example.invalid")
        XCTAssertEqual(parts.path, "/auth/provider-handoff")
        let query = Dictionary(uniqueKeysWithValues: (parts.queryItems ?? []).map { ($0.name, $0.value ?? "") })
        XCTAssertEqual(query, ["provider": "google", "challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM", "app": "ios"])
        XCTAssertEqual(ProviderSignIn.callbackScheme, "com.comicgrader.gradecast")
    }
}

final class HandoffCallbackTests: XCTestCase {
    func testTheCodeIsReadFromTheAppsReturnAddress() {
        XCTAssertEqual(ProviderSignIn.code(fromCallback: URL(string: "com.comicgrader.gradecast://signin?code=abc-123_X")!), "abc-123_X")
    }

    func testAWrongSchemeIsRefused() {
        XCTAssertNil(ProviderSignIn.code(fromCallback: URL(string: "com.comicgrader.app://signin?code=abc")!))
        XCTAssertNil(ProviderSignIn.code(fromCallback: URL(string: "https://signin?code=abc")!))
    }

    func testAWrongHostIsRefused() {
        XCTAssertNil(ProviderSignIn.code(fromCallback: URL(string: "com.comicgrader.gradecast://other?code=abc")!))
        XCTAssertNil(ProviderSignIn.code(fromCallback: URL(string: "com.comicgrader.gradecast:signin?code=abc")!))
    }

    func testAMissingOrEmptyCodeIsRefused() {
        XCTAssertNil(ProviderSignIn.code(fromCallback: URL(string: "com.comicgrader.gradecast://signin")!))
        XCTAssertNil(ProviderSignIn.code(fromCallback: URL(string: "com.comicgrader.gradecast://signin?code=")!))
        XCTAssertNil(ProviderSignIn.code(fromCallback: URL(string: "com.comicgrader.gradecast://signin?error=access_denied")!))
    }
}

final class AppleCredentialTests: XCTestCase {
    func testTheIdentityTokenIsReadAsUTF8AndTheNameKeptOnlyWhenGiven() throws {
        var name = PersonNameComponents()
        name.givenName = "Ada"; name.familyName = "Lovelace"
        let credential = try XCTUnwrap(ProviderSignIn.appleCredential(identityToken: Data("header.payload.sig".utf8), authorizationCode: Data("code".utf8),
                                                                       rawNonce: "raw", fullName: name))
        XCTAssertEqual(credential, .apple(identityToken: "header.payload.sig", authorizationCode: "code", rawNonce: "raw", givenName: "Ada", familyName: "Lovelace"))
        let later = try XCTUnwrap(ProviderSignIn.appleCredential(identityToken: Data("t.p.s".utf8), authorizationCode: Data("code".utf8), rawNonce: "raw",
                                                                  fullName: PersonNameComponents()))
        XCTAssertEqual(later, .apple(identityToken: "t.p.s", authorizationCode: "code", rawNonce: "raw", givenName: nil, familyName: nil))
        XCTAssertNil(ProviderSignIn.appleCredential(identityToken: nil, authorizationCode: Data("code".utf8), rawNonce: "raw", fullName: nil))
        XCTAssertNil(ProviderSignIn.appleCredential(identityToken: Data(), authorizationCode: Data("code".utf8), rawNonce: "raw", fullName: nil))
    }
}

@MainActor
final class ProviderSignInFlowTests: XCTestCase {
    private func model(vault: MemoryVault = MemoryVault(), auth: FakeAuthTransport,
                       defaults: UserDefaults = scratchDefaults()) throws -> AppModel {
        let session = try AccountSession(origin: origin(), vault: vault, transport: auth)
        return AppModel(config: ServerConfig(api: apiBase, web: webBase), session: session, http: FakeHTTP(),
                        owner: AccountOwner(defaults: defaults, clearLocalData: {}), defaults: defaults)
    }

    private let apple = ProviderCredential.apple(identityToken: "apple.id.token", authorizationCode: "code", rawNonce: "raw-nonce",
                                                 givenName: "Ada", familyName: "Lovelace")
    private let google = ProviderCredential.google(code: "one-time-code", verifier: "the-verifier")
    private let signUp = ProviderSignUp(inviteCode: " INVITE ",
                                        consent: SignUpConsent(termsVersion: "t1", privacyVersion: "p1", trainingOptIn: true))

    private func signupRequired(email: Any = "new@example.invalid") -> (Int, [String: Any]) {
        (409, ["detail": ["code": "signup_required", "message": "Enter an invite code to create your account.", "email": email]])
    }

    func testAppleSendsTheTokenRawNonceDeviceClientAndNameAndStoresTheSignIn() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.providerApple] = (200, loginReply("owner-A", email: "ada@example.invalid"))
        let vault = MemoryVault()
        let app = try model(vault: vault, auth: auth)
        await app.start()
        await app.signIn(with: apple)
        XCTAssertEqual(auth.actions, [.providerApple])
        let body = try XCTUnwrap(auth.bodies.first)
        XCTAssertEqual(body["id_token"] as? String, "apple.id.token")
        XCTAssertEqual(body["authorization_code"] as? String, "code")
        XCTAssertEqual(body["nonce"] as? String, "raw-nonce")
        XCTAssertEqual(body["client_type"] as? String, "ios")
        XCTAssertTrue((body["device_id"] as? String)?.hasPrefix("ios-") == true)
        XCTAssertEqual(body["given_name"] as? String, "Ada")
        XCTAssertEqual(body["family_name"] as? String, "Lovelace")
        XCTAssertNil(body["invite_code"])
        XCTAssertEqual(app.phase, .signedIn(subject: "owner-A"))
        XCTAssertEqual(app.email, "ada@example.invalid")
        XCTAssertNotNil(try vault.load(), "the tokens are kept as a password sign-in keeps them")
        XCTAssertNil(app.providerSignUp)
    }

    func testTheProviderRoutesAreTheContractsPaths() {
        XCTAssertEqual(origin().endpoint(.providerApple).path, "/api/auth/provider/apple")
        XCTAssertEqual(origin().endpoint(.providerGoogle).path, "/api/auth/provider/google")
        XCTAssertEqual(origin().endpoint(.providerRedeem).path, "/api/auth/provider/redeem")
    }

    func testGoogleRedeemsTheCodeWithTheVerifier() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.providerRedeem] = (200, loginReply("owner-G", email: "g@example.invalid"))
        let app = try model(auth: auth)
        await app.start()
        await app.signIn(with: google)
        XCTAssertEqual(auth.actions, [.providerRedeem])
        let body = try XCTUnwrap(auth.bodies.first)
        XCTAssertEqual(body["code"] as? String, "one-time-code")
        XCTAssertEqual(body["verifier"] as? String, "the-verifier")
        XCTAssertEqual(body["client_type"] as? String, "ios")
        XCTAssertNotNil(body["device_id"] as? String)
        XCTAssertNil(body["id_token"])
        XCTAssertEqual(app.phase, .signedIn(subject: "owner-G"))
    }

    func testSignupRequiredAsksForTheInviteAndResendsTheSameAppleTokenWithIt() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.providerApple] = signupRequired()
        let app = try model(auth: auth)
        await app.start()
        await app.signIn(with: apple)
        XCTAssertEqual(app.phase, .signedOut)
        let prompt = try XCTUnwrap(app.providerSignUp)
        XCTAssertEqual(prompt.email, "new@example.invalid")
        XCTAssertEqual(prompt.message, "Enter an invite code to create your account.")
        XCTAssertEqual(prompt.credential, apple)

        auth.replies[.providerApple] = (200, loginReply("owner-N", email: "new@example.invalid"))
        await app.completeProviderSignUp(signUp)
        XCTAssertEqual(auth.actions, [.providerApple, .providerApple])
        let first = auth.bodies[0], second = auth.bodies[1]
        XCTAssertEqual(second["id_token"] as? String, first["id_token"] as? String)
        XCTAssertEqual(second["nonce"] as? String, "raw-nonce")
        XCTAssertEqual(second["device_id"] as? String, first["device_id"] as? String)
        XCTAssertEqual(second["invite_code"] as? String, "INVITE")
        XCTAssertEqual(second["accepted_terms_version"] as? String, "t1")
        XCTAssertEqual(second["accepted_privacy_version"] as? String, "p1")
        XCTAssertEqual(second["training_opt_in"] as? Bool, true)
        XCTAssertEqual(app.phase, .signedIn(subject: "owner-N"))
        XCTAssertNil(app.providerSignUp)
    }

    func testSignupRequiredResendsTheSameGoogleCodeAndVerifier() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.providerRedeem] = signupRequired(email: NSNull())
        let app = try model(auth: auth)
        await app.start()
        await app.signIn(with: google)
        let prompt = try XCTUnwrap(app.providerSignUp)
        XCTAssertNil(prompt.email, "the token may carry no email")
        auth.replies[.providerRedeem] = (200, loginReply("owner-G"))
        await app.completeProviderSignUp(signUp)
        let second = try XCTUnwrap(auth.bodies.last)
        XCTAssertEqual(second["code"] as? String, "one-time-code")
        XCTAssertEqual(second["verifier"] as? String, "the-verifier")
        XCTAssertEqual(second["invite_code"] as? String, "INVITE")
        XCTAssertEqual(app.phase, .signedIn(subject: "owner-G"))
    }

    func testAWrongInviteOnTheResendKeepsTheStepOpenWithTheServersWords() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.providerApple] = signupRequired()
        let app = try model(auth: auth)
        await app.start()
        await app.signIn(with: apple)
        auth.replies[.providerApple] = (400, ["detail": "That invite code is not valid."])
        await app.completeProviderSignUp(signUp)
        XCTAssertEqual(app.phase, .signedOut)
        XCTAssertNotNil(app.providerSignUp, "the person can correct the code and send again")
        XCTAssertEqual(app.providerSignUp?.error, "That invite code is not valid.")
        app.cancelProviderSignUp()
        XCTAssertNil(app.providerSignUp)
    }

    func testA401ShowsTheServersWords() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.providerApple] = (401, ["detail": "That sign-in could not be checked. Try again."])
        let app = try model(auth: auth)
        await app.start()
        await app.signIn(with: apple)
        XCTAssertEqual(app.phase, .signedOut)
        XCTAssertEqual(app.notice, "That sign-in could not be checked. Try again.")
        XCTAssertNil(app.providerSignUp)
    }

    func testA403ShowsTheServersWords() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.providerRedeem] = (403, ["detail": "New accounts are not open yet."])
        let app = try model(auth: auth)
        await app.start()
        await app.signIn(with: google)
        XCTAssertEqual(app.phase, .signedOut)
        XCTAssertEqual(app.notice, "New accounts are not open yet.")
    }

    func testTheInviteCanGoWithTheFirstRequestFromTheCreateAccountScreen() async throws {
        let auth = FakeAuthTransport()
        auth.replies[.providerApple] = (200, loginReply("owner-N"))
        let app = try model(auth: auth)
        await app.start()
        await app.signIn(with: apple, signUp: signUp)
        XCTAssertEqual(auth.bodies.first?["invite_code"] as? String, "INVITE")
        XCTAssertEqual(app.phase, .signedIn(subject: "owner-N"))
    }
}
