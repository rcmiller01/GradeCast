import Foundation
import GradeCastKit
import ImageIO
import UIKit

/// One guided audit on the phone (Robert, 15 Nov): the same review the web edits, opened from the server, every
/// answer saved back a moment later. Answers not yet saved are kept on the phone (and the exact save is sent again
/// with the same id after a dropped connection), so closing the app loses nothing.
@MainActor
final class GuidedAuditStore: ObservableObject {
    enum Phase: Equatable { case loading, review, photos, checklist, finished, failed(String) }
    enum SaveState: Equatable { case saved, saving, waiting(String), conflict(String) }

    @Published private(set) var phase: Phase = .loading
    @Published private(set) var revision = 0
    @Published private(set) var queue: [AuditQueueEntry] = []
    @Published var index = 0
    @Published var photoAt = 0
    @Published private(set) var lookedOver = false
    @Published var returnTo: Phase?
    @Published private(set) var save: SaveState = .saved
    @Published private(set) var images: [String: UIImage] = [:]
    @Published var finishError: String?
    @Published private(set) var finishing = false

    private(set) var draft: AuditDraft?
    private(set) var coverOutlines: [String: [[Double]]] = [:]
    private let app: AppModel
    private let submissionID: String
    private var jobID = ""
    private var version = 0
    /// A save sent without an answer yet: sent again exactly, with the same id, until the server answers.
    private var pending: Pending?
    /// The newest answers, not yet sent; they go once `pending` is answered, on the version it gives.
    private var latest: Data?
    private var latestCompleted = false
    private var saveTask: Task<Void, Never>?
    private var activeSeconds = 0
    private var activeSince: Date?

    private struct Pending: Codable {
        let mutationID: UUID
        let version: Int
        let jobID: String
        let cases: Data
        let completed: Bool
        // Keep the original request body on retries. Older on-device drafts have no saved metadata.
        let reviewEverything: Bool?
        let selectedCaseID: String?
        let seconds: Int?
    }
    private struct Kept: Codable { let pending: Pending?; let latest: Data?; let version: Int; let jobID: String }

    init(app: AppModel, submissionID: String) {
        self.app = app
        self.submissionID = submissionID
    }

    var guide: AuditGuide? { draft?.guide }
    var entry: AuditQueueEntry? { queue.indices.contains(index) ? queue[index] : nil }

    // MARK: opening

    func open() async {
        do {
            let review = try await app.captureAPI.review(submissionID)
            if review.state == "completed" { phase = .finished; return }
            jobID = review.jobID
            version = review.version
            activeSeconds = review.activeSeconds ?? 0
            coverOutlines = review.coverOutlines
            var cases = review.cases
            // Answers this phone made that never reached the server, on this same version of the review.
            if let kept = readKept(), kept.jobID == review.jobID, kept.version == review.version || kept.pending?.version == review.version,
               let newest = kept.latest ?? kept.pending?.cases,
               let saved = try? JSONSerialization.jsonObject(with: newest) as? [[String: Any]] {
                cases = saved
                pending = kept.pending
                latest = kept.latest
            } else {
                clearKept()
            }
            let draft = AuditDraft(cases: cases, guide: review.guide, reviewEverything: review.reviewEverything)
            self.draft = draft
            queue = draft.buildQueue()
            if let next = draft.nextWaiting(queue: queue) { index = next; phase = .review }
            else { photoAt = 0; phase = .photos }
            resumeClock()
            if pending != nil || latest != nil { scheduleSave(after: 0) }
            await loadPhotos(draft)
        } catch {
            phase = .failed((error as? LocalizedError)?.errorDescription ?? "The audit could not be opened.")
        }
    }

    /// All the photos at once, the one in front of the tester first.
    private func loadPhotos(_ draft: AuditDraft) async {
        let first = entry?.caseID
        let wanted = draft.caseIDs.sorted { a, _ in a == first }.compactMap { id in draft.imageURI(caseID: id).map { (id, $0) } }
        let api = app.captureAPI
        await withTaskGroup(of: (String, UIImage?).self) { group in
            for (caseID, uri) in wanted where images[caseID] == nil {
                group.addTask { (caseID, (try? await api.photo(uri)).flatMap(Self.downsampled)) }
            }
            for await (caseID, image) in group { if let image { images[caseID] = image } }
        }
    }

    /// Big enough to zoom four times into a box, small enough for the phone's memory.
    nonisolated private static func downsampled(_ data: Data) -> UIImage? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: 3000] as CFDictionary) else { return nil }
        return UIImage(cgImage: image)
    }

    // MARK: answers

    /// Runs one change on the draft, then saves a moment later.
    func edit(_ change: (AuditDraft) -> Void) {
        guard let draft else { return }
        change(draft)
        revision += 1
        stage()
    }

    func addBox(caseID: String, bbox: [Double]) {
        guard let draft, let id = draft.addBox(caseID: caseID, bbox: bbox) else { return }
        queue.append(AuditQueueEntry(caseID: caseID, proposalID: id, doubtful: false))
        if phase == .photos { returnTo = .photos }
        index = queue.count - 1
        phase = .review
        revision += 1
        stage()
    }

    /// Opens any box from the last screen, even one the first pass settled; Next comes back to it.
    func look(caseID: String, proposalID: String) {
        if let at = queue.firstIndex(where: { $0.caseID == caseID && $0.proposalID == proposalID }) { index = at }
        else { queue.append(AuditQueueEntry(caseID: caseID, proposalID: proposalID, doubtful: false)); index = queue.count - 1 }
        returnTo = .checklist
        phase = .review
    }

    func answer(at: Int) { index = at; returnTo = .checklist; phase = .review }

    func next() {
        if let back = returnTo { phase = back; returnTo = nil }
        else if let next = draft?.nextWaiting(queue: queue, after: index) { index = next }
        else if !lookedOver { photoAt = 0; phase = .photos }
        else { phase = .checklist }
    }

    func back() { if index > 0 { index -= 1 } }

    func nextPhoto() {
        guard let draft else { return }
        if photoAt + 1 < draft.caseIDs.count { photoAt += 1 } else { lookedOver = true; phase = .checklist }
    }

    func previousPhoto() {
        if photoAt > 0 { photoAt -= 1 } else if !queue.isEmpty { index = queue.count - 1; phase = .review }
    }

    func backFromChecklist() {
        guard let draft else { return }
        if let first = draft.waiting(queue: queue).first { index = first.at; phase = .review }
        else { photoAt = max(0, draft.caseIDs.count - 1); phase = .photos }
    }

    // MARK: saving

    private func stage(completed: Bool = false) {
        guard let draft, let cases = try? JSONSerialization.data(withJSONObject: draft.cases) else { return }
        latest = cases
        latestCompleted = completed
        writeKept()
        scheduleSave(after: completed ? 0 : 1.5)
    }

    private func scheduleSave(after seconds: Double) {
        saveTask?.cancel()
        saveTask = Task { [weak self] in
            if seconds > 0 { try? await Task.sleep(for: .seconds(seconds)) }
            guard !Task.isCancelled else { return }
            await self?.send()
        }
    }

    func retrySave() { scheduleSave(after: 0) }

    private var sending = false

    /// Sends what is waiting, one save at a time: first a save that got no answer (exactly as it was), then the
    /// newest answers on the version the server gave. True when nothing is left to send.
    @discardableResult
    private func send() async -> Bool {
        if sending { return false }
        sending = true
        defer { sending = false }
        while true {
            if pending == nil, let newest = latest {
                pending = Pending(mutationID: UUID(), version: version, jobID: jobID, cases: newest, completed: latestCompleted,
                                  reviewEverything: draft?.reviewEverything, selectedCaseID: entry?.caseID ?? draft?.caseIDs.first,
                                  seconds: secondsSoFar())
                latest = nil
                writeKept()
            }
            guard let out = pending, let cases = try? JSONSerialization.jsonObject(with: out.cases) as? [[String: Any]] else {
                save = .saved
                return true
            }
            save = .saving
            do {
                let answer = try await app.captureAPI.saveReview(submissionID, ReviewSave(
                    version: out.version, jobID: out.jobID, mutationID: out.mutationID, cases: cases,
                    selectedCaseID: out.selectedCaseID ?? draft?.caseIDs.first, completed: out.completed,
                    activeSeconds: out.seconds ?? secondsSoFar(), reviewEverything: out.reviewEverything ?? false))
                version = answer.version
                pending = nil
                if latest == nil { clearKept() } else { writeKept() }
            } catch let refusal as APIRefusal where refusal.status == 409 {
                save = .conflict("This audit was changed somewhere else (the web, or another phone). Your answers here are kept on this phone; open the audit on the web to see the saved one.")
                return false
            } catch let refusal as APIRefusal where refusal.status == 422 {
                // The server named something unanswered; the answers stay on the phone.
                pending = nil
                save = .waiting(refusal.message)
                return false
            } catch {
                save = .waiting((error as? LocalizedError)?.errorDescription ?? "Not saved yet.")
                return false
            }
        }
    }

    /// Saves the finished audit. The server checks every box was answered, as the web's Finish does.
    func finish() async {
        guard draft != nil, !finishing, phase != .finished else { return }
        finishing = true
        finishError = nil
        defer { finishing = false }
        saveTask?.cancel()
        stage(completed: true)
        saveTask?.cancel()
        if await send() {
            pauseClock()
            phase = .finished
        } else if case .waiting(let words) = save {
            finishError = words
        } else if case .conflict(let words) = save {
            finishError = words
        }
    }

    // MARK: the time spent (sent as active_seconds, as the web counts it)

    func resumeClock() { if activeSince == nil { activeSince = Date() } }

    func pauseClock() {
        if let since = activeSince { activeSeconds += Int(Date().timeIntervalSince(since)) }
        activeSince = nil
    }

    private func secondsSoFar() -> Int {
        activeSeconds + (activeSince.map { Int(Date().timeIntervalSince($0)) } ?? 0)
    }

    // MARK: kept on the phone

    private var keptFile: URL? {
        guard let subject = app.subject else { return nil }
        return LocalData.root.appendingPathComponent(subject).appendingPathComponent("audits")
            .appendingPathComponent("\(submissionID).json")
    }

    private func writeKept() {
        guard let file = keptFile, let data = try? JSONEncoder().encode(Kept(pending: pending, latest: latest, version: version, jobID: jobID))
        else { return }
        try? FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? data.write(to: file, options: [.atomic, .completeFileProtection])
    }

    private func readKept() -> Kept? {
        guard let file = keptFile, let data = try? Data(contentsOf: file) else { return nil }
        return try? JSONDecoder().decode(Kept.self, from: data)
    }

    private func clearKept() { if let file = keptFile { try? FileManager.default.removeItem(at: file) } }
}
