import Foundation
import SuppliedPhotoUpload

/// The upload module's transport over an ordinary (not background) session, so the coordinator's create,
/// per-view upload, readback and complete run while the app is open (alpha plan M5.3). Every step keeps its
/// idempotent identity in the coordinator's journal, so a dropped network or a closed app is resumed with the
/// next `resume()`, from where it stopped. Redirects are never followed (the client refuses them), which the
/// background transport cannot promise (SuppliedPhotoUpload/README.md); continuing an upload while the app is
/// suspended needs that transport accepted on a real iPhone first (plan 5.6).
public final class ForegroundUploadTransport: UploadTransport, @unchecked Sendable {
    private let http: any HTTPClient
    public init(http: any HTTPClient) { self.http = http }

    public func send(_ request: UploadRequest, bearer: String) async throws -> UploadResponse {
        var wire = URLRequest(url: request.url)
        wire.httpMethod = request.method
        wire.timeoutInterval = 120
        wire.setValue("application/json", forHTTPHeaderField: "Accept")
        wire.setValue(Wire.userAgent, forHTTPHeaderField: "User-Agent")
        wire.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
        wire.setValue(request.operationID, forHTTPHeaderField: "Idempotency-Key")
        if let file = request.bodyFile {
            wire.httpBody = try Data(contentsOf: file)
            if let type = request.contentType { wire.setValue(type, forHTTPHeaderField: "Content-Type") }
        }
        do {
            let (data, response) = try await http.send(wire)
            return UploadResponse(status: response.statusCode, body: data)
        } catch {
            throw UploadFailure.networkInterrupted
        }
    }

    public func cancelForAccountChange() async {}
    public func processingCheckpoint() async {}
    public func processingBegan() async {}
}
