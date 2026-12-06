import Foundation
import XCTest
@testable import SuppliedPhotoUpload

private final class ChallengeSender: NSObject, URLAuthenticationChallengeSender {
    func use(_ credential: URLCredential, for challenge: URLAuthenticationChallenge) {}
    func continueWithoutCredential(for challenge: URLAuthenticationChallenge) {}
    func cancel(_ challenge: URLAuthenticationChallenge) {}
}

final class BackgroundTrustPolicyTests: XCTestCase {
    private func space(host: String = "uploads.example.invalid", port: Int = 443,
                       scheme: String = "https", method: String = NSURLAuthenticationMethodServerTrust) -> URLProtectionSpace {
        URLProtectionSpace(host: host, port: port, protocol: scheme, realm: nil, authenticationMethod: method)
    }
    private func policy(_ origin: String = "https://uploads.example.invalid/api") -> UploadServerTrustPolicy {
        UploadServerTrustPolicy(origin: URL(string: origin)!)
    }

    func testAllowedOriginUsesDefaultTrustWithoutCredentialBypass() {
        XCTAssertEqual(policy().disposition(for: space(), suspended: false), .performDefaultHandling)
        XCTAssertEqual(policy("https://UPLOADS.EXAMPLE.INVALID:443/api").disposition(
            for: space(host: "Uploads.Example.Invalid"), suspended: false), .performDefaultHandling)
        XCTAssertEqual(policy("https://uploads.example.invalid:8443").disposition(
            for: space(port: 8443), suspended: false), .performDefaultHandling)
    }

    func testWrongOriginAndUnsupportedAuthenticationFailClosed() {
        let rejected = [
            space(host: "other.example.invalid"), space(host: "sub.uploads.example.invalid"),
            space(host: "uploads.example.invalid.attacker.invalid"), space(host: "uploads.example.invalid."),
            space(port: 8443), space(port: 0), space(scheme: "http"), space(scheme: "ftp"),
            space(method: NSURLAuthenticationMethodHTTPBasic), space(method: NSURLAuthenticationMethodClientCertificate),
            URLProtectionSpace(proxyHost: "uploads.example.invalid", port: 443, type: NSURLProtectionSpaceHTTPSProxy,
                               realm: nil, authenticationMethod: NSURLAuthenticationMethodServerTrust)
        ]
        for candidate in rejected {
            XCTAssertEqual(policy().disposition(for: candidate, suspended: false), .cancelAuthenticationChallenge)
        }
        XCTAssertEqual(policy("http://127.0.0.1:443").disposition(
            for: space(host: "127.0.0.1"), suspended: false), .cancelAuthenticationChallenge)
        XCTAssertEqual(policy("https://uploads.example.invalid:8443").disposition(
            for: space(), suspended: false), .cancelAuthenticationChallenge)
    }

    func testSuspensionRejectsPreviouslyAllowedOrigin() {
        XCTAssertEqual(policy().disposition(for: space(), suspended: true), .cancelAuthenticationChallenge)
    }

    private func decision(_ transport: BackgroundFileTransport, _ protectionSpace: URLProtectionSpace) -> URLSession.AuthChallengeDisposition? {
        let challenge = URLAuthenticationChallenge(protectionSpace: protectionSpace, proposedCredential: nil,
            previousFailureCount: 0, failureResponse: nil, error: nil, sender: ChallengeSender())
        var result: URLSession.AuthChallengeDisposition?
        transport.urlSession(URLSession.shared, didReceive: challenge) { disposition, credential in
            XCTAssertNil(credential, "The gate must never substitute credentials for system validation")
            result = disposition
        }
        return result
    }

    func testDelegateRestoresJournalPolicyAndRefusesAccountOrOriginRebinding() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let scan = UUID()
        let origin = try UploadOrigin(baseURL: URL(string: "https://uploads.example.invalid:8443/api")!)
        _ = try BackgroundFileTransport(directory: directory, accountID: "owner-a", scanID: scan, origin: origin)
        let restored = try BackgroundFileTransport(directory: directory, accountID: "owner-a", scanID: scan, origin: origin)
        XCTAssertEqual(decision(restored, space(port: 8443)), .performDefaultHandling)
        XCTAssertEqual(decision(restored, space()), .cancelAuthenticationChallenge)
        XCTAssertEqual(decision(restored, space(host: "other.invalid", port: 8443)), .cancelAuthenticationChallenge)
        XCTAssertThrowsError(try BackgroundFileTransport(directory: directory, accountID: "owner-b", scanID: scan, origin: origin))
        XCTAssertThrowsError(try BackgroundFileTransport(directory: directory, accountID: "owner-a", scanID: scan,
            origin: UploadOrigin(baseURL: URL(string: "https://other.invalid:8443/api")!)))
    }

    func testActualAccountCancellationFencesDelegateWithoutSendingRequests() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let transport = try BackgroundFileTransport(directory: directory, accountID: "owner-a", scanID: UUID(),
            origin: UploadOrigin(baseURL: URL(string: "https://uploads.example.invalid")!))
        XCTAssertEqual(decision(transport, space()), .performDefaultHandling)
        await transport.cancelForAccountChange()
        XCTAssertEqual(decision(transport, space()), .cancelAuthenticationChallenge)
    }
}
