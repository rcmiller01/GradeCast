import Foundation
import XCTest
@testable import SuppliedPhotoAccount

/// Every URL is intercepted; this fixture never falls through to real network.
private final class FixtureProtocol: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard request.httpMethod == "POST",
              request.value(forHTTPHeaderField: "Content-Type") == "application/json",
              request.value(forHTTPHeaderField: "Cookie") == nil,
              request.value(forHTTPHeaderField: "Authorization") == nil else {
            client?.urlProtocol(self, didFailWithError: AccountFailure.invalidResponse); return
        }
        let url = request.url!
        let status = url.host == "redirect.example.invalid" ? 302 : 200
        let responseURL = url.host == "foreign-response.example.invalid" ? URL(string: "https://other.example.invalid/api/auth/login")! : url
        let response = HTTPURLResponse(url: responseURL, statusCode: status, httpVersion: nil,
            headerFields: status == 302 ? ["Location": "https://other.example.invalid/api/auth/login"] : [:])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data("{}".utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

final class AccountTransportTests: XCTestCase {
    func testOriginValidationRejectsInsecureOrCredentialBearingEndpoints() throws {
        for value in ["http://accounts.example.invalid", "http://127.0.0.1", "https://user:password@example.invalid",
                      "https://example.invalid/api", "https://example.invalid?secret=value", "https://example.invalid#fragment", "file:///tmp/auth"] {
            XCTAssertThrowsError(try AccountOrigin(URL(string: value)!))
        }
        XCTAssertThrowsError(try AccountOrigin(URL(string: "http://example.invalid")!, allowLoopbackHTTPForTests: true))
        let local = try AccountOrigin(URL(string: "http://127.0.0.1:9876")!, allowLoopbackHTTPForTests: true)
        XCTAssertEqual(local.baseURL.absoluteString, "http://127.0.0.1:9876")
        let normalized = try AccountOrigin(URL(string: "https://EXAMPLE.invalid:443/")!)
        XCTAssertEqual(normalized.identifier, "https://example.invalid")
    }

    func testTransportSendsNativeJSONWithoutCookieOrAuthorizationViaURLProtocolOnly() async throws {
        let origin = try AccountOrigin(URL(string: "https://fixture.example.invalid")!)
        let transport = EphemeralAccountTransport(origin: origin, protocolClasses: [FixtureProtocol.self])
        let response = try await transport.send(AuthRequest(action: .login, url: origin.endpoint(.login), body: Data("{}".utf8)))
        XCTAssertEqual(response.status, 200)
        XCTAssertEqual(response.body, Data("{}".utf8))
    }

    func testRedirectAndForeignResponseAreRejected() async throws {
        for host in ["redirect.example.invalid", "foreign-response.example.invalid"] {
            let origin = try AccountOrigin(URL(string: "https://\(host)")!)
            let transport = EphemeralAccountTransport(origin: origin, protocolClasses: [FixtureProtocol.self])
            do {
                _ = try await transport.send(AuthRequest(action: .login, url: origin.endpoint(.login), body: Data()))
                XCTFail("Untrusted response accepted")
            } catch { XCTAssertEqual(error as? AccountFailure, .untrustedOrigin) }
        }
    }

    func testRequestMustMatchExactActionEndpointBeforeTransport() async throws {
        let origin = try AccountOrigin(URL(string: "https://fixture.example.invalid")!)
        let transport = EphemeralAccountTransport(origin: origin, protocolClasses: [FixtureProtocol.self])
        for url in [URL(string: "https://other.example.invalid/api/auth/login")!, origin.endpoint(.refresh),
                    URL(string: "https://fixture.example.invalid/api/auth/login?token=synthetic")!] {
            do {
                _ = try await transport.send(AuthRequest(action: .login, url: url, body: Data()))
                XCTFail("Untrusted request accepted")
            } catch { XCTAssertEqual(error as? AccountFailure, .untrustedOrigin) }
        }
    }

    func testDelegateRejectsSameOriginAndCrossOriginRedirectWithoutReplay() {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [FixtureProtocol.self]
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        let url = URL(string: "https://fixture.example.invalid/api/auth/login")!
        let task = session.dataTask(with: url) // Never resumed; no network access.
        let response = HTTPURLResponse(url: url, statusCode: 307, httpVersion: nil, headerFields: nil)!
        for target in [url, URL(string: "https://other.example.invalid/api/auth/login")!] {
            var called = false
            RedirectGuard().urlSession(session, task: task, willPerformHTTPRedirection: response,
                newRequest: URLRequest(url: target)) { request in
                    called = true; XCTAssertNil(request)
                }
            XCTAssertTrue(called)
        }
    }
}
