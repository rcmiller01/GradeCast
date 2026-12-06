import Foundation
import GradeCastKit
import SuppliedPhotoCore
import SuppliedPhotoUpload

/// The phone's scans for the signed-in account (alpha plan M5.2-5.3): one scan being photographed at a time,
/// and the scans sent or being sent. Each scan is a folder: the capture session (photos kept byte for byte)
/// and, once sent, the upload module's journal in `upload/`. Nothing here is deleted by the app; deleting the
/// account clears it, and a different account signing in clears it (decision 18).
@MainActor
final class ScanStore: ObservableObject {
    struct Sent: Identifiable, Equatable {
        let scanID: UUID
        let state: UploadState
        let directory: URL
        var id: UUID { scanID }
    }

    @Published private(set) var current: CaptureSession?
    @Published private(set) var sent: [Sent] = []
    @Published var message: String?
    @Published private(set) var sending: Set<UUID> = []

    private let app: AppModel
    private var subject: String

    init(app: AppModel, subject: String) {
        self.app = app
        self.subject = subject
        load()
    }

    private var root: URL { LocalData.root.appendingPathComponent(subject, isDirectory: true).appendingPathComponent("scans", isDirectory: true) }
    private var currentPointer: URL { root.appendingPathComponent("current.txt") }

    func load() {
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        if let id = try? String(contentsOf: currentPointer, encoding: .utf8),
           FileManager.default.fileExists(atPath: root.appendingPathComponent(id).appendingPathComponent("scan.json").path) {
            do { current = try CaptureSession(directory: root.appendingPathComponent(id)) }
            catch { message = error.localizedDescription }
        }
        reloadSent()
    }

    func reloadSent() {
        let folders = (try? FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: [.creationDateKey])) ?? []
        sent = folders.compactMap { folder in
            let journal = folder.appendingPathComponent("upload/upload.json")
            guard let data = try? Data(contentsOf: journal), let state = try? JSONDecoder().decode(UploadState.self, from: data),
                  state.accountID == subject else { return nil }
            return Sent(scanID: state.scanID, state: state, directory: folder)
        }
        .sorted { ($0.directory.creationDate ?? .distantPast) > ($1.directory.creationDate ?? .distantPast) }
    }

    func start(plan: ServedPlan) {
        let id = UUID().uuidString.lowercased()
        do {
            current = try CaptureSession(directory: root.appendingPathComponent(id), plan: plan)
            try id.write(to: currentPointer, atomically: true, encoding: .utf8)
            message = nil
        } catch { message = error.localizedDescription }
    }

    /// Puts the scan being photographed aside; its photos stay on the phone.
    func discardCurrent() {
        try? FileManager.default.removeItem(at: currentPointer)
        current = nil
    }

    /// Freezes the accepted photos into the upload journal and starts sending. Retakes after this need a new scan.
    func send(sameComic: Bool) async -> UUID? {
        // The scan's folder is the one the pointer names.
        guard let session = current, let name = try? String(contentsOf: currentPointer, encoding: .utf8) else { return nil }
        let folder = root.appendingPathComponent(name)
        do {
            _ = try UploadCoordinator.prepare(directory: folder.appendingPathComponent("upload"), snapshot: session.snapshot,
                                              originals: session.originals, accountID: subject, sameComicAcknowledged: sameComic)
        } catch {
            message = Self.words(error as? UploadFailure)
            return nil
        }
        let scanID = session.snapshot.scanID
        try? FileManager.default.removeItem(at: currentPointer)
        current = nil
        reloadSent()
        await resume(scanID)
        return scanID
    }

    /// Sends (or carries on sending) one scan, from where it stopped. Never on a timer: on opening, on Send,
    /// and on "Try again".
    func resume(_ scanID: UUID) async {
        guard !sending.contains(scanID), let entry = sent.first(where: { $0.scanID == scanID }),
              entry.state.jobID == nil else { return }
        sending.insert(scanID)
        defer { sending.remove(scanID); reloadSent() }
        do {
            let originals = try OriginalStore(directory: entry.directory.appendingPathComponent("originals"))
            let coordinator = try UploadCoordinator(
                directory: entry.directory.appendingPathComponent("upload"), originals: originals, accountID: subject,
                origin: try UploadOrigin(baseURL: app.config.api), transport: ForegroundUploadTransport(http: app.http),
                authorize: { [app] in try await app.uploadAuthorization() })
            _ = try await coordinator.resume()
            message = nil
        } catch {
            message = Self.words(error as? UploadFailure)
        }
    }

    /// Every scan not yet handed to the server, carried on (when the Scan tab opens).
    func resumeUnsent() async {
        for entry in sent where entry.state.jobID == nil && entry.state.attention != .integrityMismatch {
            await resume(entry.scanID)
        }
    }

    static func words(_ failure: UploadFailure?) -> String {
        switch failure {
        case .incompleteInput: return "Every required view needs an accepted photo, and they must all be of the same comic."
        case .networkInterrupted: return "The upload stopped: no connection. It carries on from where it stopped when you try again."
        case .authenticationRequired: return "Your sign-in has expired. Sign in again and the upload carries on."
        case .accountChanged: return "A different account is signed in. This scan belongs to the account that took it."
        case .serverRejected: return "The server did not accept this scan. Try again, or report a problem on the web."
        case .integrityMismatch: return "A photo on this phone no longer matches what was taken. It is kept; report a problem on the web."
        case .invalidResponse, .untrustedOrigin, .invalidJournal: return "The upload could not be checked. Try again."
        case .alreadyRunning: return "This scan is already being sent."
        case nil: return "The upload stopped. Try again."
        }
    }
}

private extension URL {
    var creationDate: Date? { (try? resourceValues(forKeys: [.creationDateKey]))?.creationDate }
}
