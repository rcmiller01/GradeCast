import Foundation

/// Where the app talks to: the API (the capture edge, the same host the Android beta uses) and the web app
/// (for the audit, model-key setup and report a problem, which stay on the web).
public struct ServerConfig: Sendable, Equatable {
    public let api: URL
    public let web: URL
    public init(api: URL, web: URL) { self.api = api; self.web = web }

    /// Read from the app's Info.plist (`GradeCastServerBaseURL`, `GradeCastWebBaseURL`), set by the build.
    public static func fromBundle(_ bundle: Bundle = .main) -> ServerConfig? {
        guard let api = (bundle.object(forInfoDictionaryKey: "GradeCastServerBaseURL") as? String).flatMap(URL.init(string:)),
              let web = (bundle.object(forInfoDictionaryKey: "GradeCastWebBaseURL") as? String).flatMap(URL.init(string:)),
              api.scheme == "https", web.scheme == "https"
        else { return nil }
        return ServerConfig(api: api, web: web)
    }
}

/// One HTTP exchange. The app uses `URLSessionHTTPClient`; tests answer from a table.
public protocol HTTPClient: Sendable {
    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse)
}

/// The server said no, or could not be reached. `message` is what to show: the server's own words when it
/// gave any (`{"detail": "..."}` or `{"detail": {"message": "..."}}`), else the caller's fallback.
public struct APIRefusal: Error, LocalizedError, Equatable, Sendable {
    public let status: Int?
    public let message: String
    public init(status: Int?, message: String) { self.status = status; self.message = message }
    public var errorDescription: String? { message }
}

/// An ephemeral session: no cookies, no cache, no credential store, and no redirects followed (a redirect
/// would carry the bearer token to wherever it points).
public final class URLSessionHTTPClient: NSObject, HTTPClient, URLSessionTaskDelegate, @unchecked Sendable {
    private lazy var session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCredentialStorage = nil
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 120
        return URLSession(configuration: config, delegate: self, delegateQueue: nil)
    }()

    public override init() { super.init() }

    public func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        return (data, http)
    }

    public func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                           newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

enum Wire {
    static let userAgent = "GradeCast-iOS/1"

    static func request(_ base: URL, _ path: String, method: String = "GET", query: [URLQueryItem] = [],
                        bearer: String? = nil, json: [String: Any]? = nil) throws -> URLRequest {
        var parts = URLComponents(url: base.appendingPathComponent(path), resolvingAgainstBaseURL: false)!
        if !query.isEmpty { parts.queryItems = query }
        var request = URLRequest(url: parts.url!)
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        // The edge refuses requests without a User-Agent.
        request.setValue(userAgent, forHTTPHeaderField: "User-Agent")
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        if let bearer { request.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization") }
        if let json {
            request.httpBody = try JSONSerialization.data(withJSONObject: json)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return request
    }

    /// Sends and returns the body of a 2xx answer; anything else becomes an `APIRefusal`.
    static func call(_ http: any HTTPClient, _ request: URLRequest, fallback: String,
                     statusMessages: [Int: String] = [:]) async throws -> Data {
        let data: Data, response: HTTPURLResponse
        do { (data, response) = try await http.send(request) }
        catch is CancellationError { throw CancellationError() }
        catch { throw APIRefusal(status: nil, message: "\(fallback) Check the connection and try again.") }
        if (200..<300).contains(response.statusCode) { return data }
        if let fixed = statusMessages[response.statusCode] {
            throw APIRefusal(status: response.statusCode, message: fixed)
        }
        throw APIRefusal(status: response.statusCode, message: serverWords(data) ?? fallback)
    }

    static func decode<T: Decodable>(_ type: T.Type, _ data: Data, fallback: String) throws -> T {
        do { return try JSONDecoder().decode(type, from: data) }
        catch { throw APIRefusal(status: nil, message: fallback) }
    }

    /// `{"detail": "..."}` or `{"detail": {"message": "..."}}`; a validation list or a proxy's page is not shown.
    static func serverWords(_ data: Data) -> String? {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        let detail = object["detail"]
        let text = (detail as? String) ?? ((detail as? [String: Any])?["message"] as? String)
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed?.isEmpty == false ? trimmed : nil
    }
}
