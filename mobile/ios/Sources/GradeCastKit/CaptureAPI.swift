import Foundation
import SuppliedPhotoCore

/// GET /capture-submissions/jobs/{job_id}. `message` is the server's own phase wording, shown as served.
public struct JobStatus: Decodable, Sendable, Equatable {
    public let jobID: String
    public let status: String
    public let progress: Double
    public let message: String?
    public let submissionID: String?
    public let failure: JobFailure?
    public var finished: Bool { status == "complete" || status == "failed" }
    /// The server's phase words, or nil when the message is an internal stage code ("materializing_uploads"):
    /// one word with an underscore and no spaces. The phone never supplies phase words of its own.
    public var shownMessage: String? {
        guard let text = message?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else { return nil }
        let code = !text.contains(" ") && text.contains("_") && text == text.lowercased()
        return code ? nil : text
    }

    enum CodingKeys: String, CodingKey {
        case jobID = "job_id", status, progress, message, submissionID = "submission_id", failure
    }
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        jobID = try c.decode(String.self, forKey: .jobID)
        status = try c.decodeIfPresent(String.self, forKey: .status) ?? "pending"
        progress = try c.decodeIfPresent(Double.self, forKey: .progress) ?? 0
        message = try c.decodeIfPresent(String.self, forKey: .message)
        submissionID = try c.decodeIfPresent(String.self, forKey: .submissionID)
        failure = try c.decodeIfPresent(JobFailure.self, forKey: .failure)
    }
}

public struct JobFailure: Decodable, Sendable, Equatable {
    public let code: String?
    public let message: String
    public let retryable: Bool?
}

/// One comic in History (GET /capture-submissions/audit-queue). `grade` exists only once its audit is locked.
public struct HistoryItem: Decodable, Sendable, Equatable, Identifiable {
    public let submissionID: String
    public let jobID: String?
    public let state: String
    public let title: String?
    public let createdAt: String?
    public let grade: String?
    public let reviewed: Int?
    public let total: Int?
    public let failure: JobFailure?
    public var id: String { submissionID }

    enum CodingKeys: String, CodingKey {
        case submissionID = "submission_id", jobID = "job_id", state, title, createdAt = "created_at", grade, reviewed, total, failure
    }
}

public struct HistoryPage: Decodable, Sendable, Equatable {
    public let items: [HistoryItem]
    public let nextCursor: String?
    enum CodingKeys: String, CodingKey { case items, nextCursor = "next_cursor" }
}

public struct ResultIdentity: Decodable, Sendable, Equatable {
    public let name: String?
    public let source: String?
}

public struct ResultCost: Decodable, Sendable, Equatable {
    /// "you" when the owner's own model key paid; otherwise GradeCast's key, at no cost to the owner.
    public let paidBy: String?
    public let costUSD: Double?
    public let costComplete: Bool?
    public let calls: Int?
    enum CodingKeys: String, CodingKey { case paidBy = "paid_by", costUSD = "cost_usd", costComplete = "cost_complete", calls }
}

public struct ResultCounts: Decodable, Sendable, Equatable {
    public let kept: Int?
    public let rejected: Int?
    public let added: Int?
}

public struct ReviewSummary: Decodable, Sendable, Equatable {
    public let comparedTo: String
    public let changes: [String]
    public let page: String
    public let observedBoxes: Int
    public let linkedPairs: Int
    public let countedBoxes: Int
    enum CodingKeys: String, CodingKey {
        case comparedTo = "compared_to", changes, page, observedBoxes = "observed_boxes",
             linkedPairs = "linked_pairs", countedBoxes = "counted_boxes"
    }
}

public struct ResultDefect: Decodable, Sendable, Equatable, Identifiable {
    public let count: Int?
    public let state: String?
    public let gradeNote: String?
    public let counted: Bool?
    enum CodingKeys: String, CodingKey {
        case count, state, gradeNote = "grade_note", counted, id, view, label, status, severity
    }
    public let id: String
    public let view: String
    public let label: String
    public let status: String
    public let severity: String?
}

/// GET /capture-submissions/{id}/result: where the comic stands, decided by the server. A grade is present only
/// in the state "ready", once its owner's audit is complete and locked (decisions 14 and 16).
public struct CaptureResult: Decodable, Sendable, Equatable {
    public let submissionID: String
    public let jobID: String?
    public let state: String
    public let title: String?
    public let grade: String?
    public let lockedAt: String?
    public let counts: ResultCounts?
    public let reviewSummary: ReviewSummary?
    public let defects: [ResultDefect]
    public let disclaimer: String?
    public let reviewed: Int?
    public let total: Int?
    public let failure: JobFailure?
    public let identity: ResultIdentity?
    public let cost: ResultCost?
    public let checkByEye: [String]
    public let notChecked: [String]
    public let emailWhenReady: Bool

    /// The owner's name for it, else the cover's reading, else the audit's title.
    public var name: String? {
        if let name = identity?.name, !name.isEmpty { return name }
        if let title, !title.isEmpty { return title }
        return nil
    }
    /// Grading that stopped on the owner's model key is paused, not failed: fix the key on the web and resume.
    public var paused: Bool { failure?.code?.hasPrefix("own_key_") == true }

    enum CodingKeys: String, CodingKey {
        case submissionID = "submission_id", jobID = "job_id", state, title, grade, lockedAt = "locked_at", counts, defects,
             disclaimer, reviewed, total, failure, identity, cost, checkByEye = "check_by_eye", notChecked = "not_checked",
             reviewSummary = "review_summary", emailWhenReady = "email_when_ready"
    }
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        submissionID = try c.decode(String.self, forKey: .submissionID)
        jobID = try c.decodeIfPresent(String.self, forKey: .jobID)
        state = try c.decode(String.self, forKey: .state)
        title = try c.decodeIfPresent(String.self, forKey: .title)
        grade = try c.decodeIfPresent(String.self, forKey: .grade)
        lockedAt = try c.decodeIfPresent(String.self, forKey: .lockedAt)
        counts = try c.decodeIfPresent(ResultCounts.self, forKey: .counts)
        reviewSummary = try c.decodeIfPresent(ReviewSummary.self, forKey: .reviewSummary)
        defects = (try? c.decodeIfPresent([ResultDefect].self, forKey: .defects)) ?? []
        disclaimer = try c.decodeIfPresent(String.self, forKey: .disclaimer)
        reviewed = try c.decodeIfPresent(Int.self, forKey: .reviewed)
        total = try c.decodeIfPresent(Int.self, forKey: .total)
        failure = try c.decodeIfPresent(JobFailure.self, forKey: .failure)
        identity = try c.decodeIfPresent(ResultIdentity.self, forKey: .identity)
        cost = try c.decodeIfPresent(ResultCost.self, forKey: .cost)
        checkByEye = (try? c.decodeIfPresent([String].self, forKey: .checkByEye)) ?? []
        notChecked = (try? c.decodeIfPresent([String].self, forKey: .notChecked)) ?? []
        emailWhenReady = (try? c.decodeIfPresent(Bool.self, forKey: .emailWhenReady)) ?? false
    }
}

/// One collection row (GET /api/collection/changes). Money the server produces is not shown (prices off, M2.8).
public struct CollectionItem: Decodable, Sendable, Equatable, Identifiable {
    public let id: String
    public let title: String
    public let issueNumber: String?
    public let publisher: String?
    public let year: Int?
    public let state: String
    public let grade: Double?
    public let gradeSource: String?
    public let previousGrade: Double?
    public let captureSubmissionID: String?
    public let deletedAt: String?

    public var displayName: String {
        guard let issue = issueNumber, !issue.isEmpty, issue != "-" else { return title }
        return "\(title) #\(issue)"
    }

    enum CodingKeys: String, CodingKey {
        case id, title, issueNumber = "issue_number", publisher, year, state, grade, gradeSource = "grade_source",
             previousGrade = "previous_grade", captureSubmissionID = "capture_submission_id", deletedAt = "deleted_at"
    }
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        issueNumber = try c.decodeIfPresent(String.self, forKey: .issueNumber)
        publisher = try c.decodeIfPresent(String.self, forKey: .publisher)
        year = try c.decodeIfPresent(Int.self, forKey: .year)
        state = try c.decodeIfPresent(String.self, forKey: .state) ?? "owned"
        grade = try c.decodeIfPresent(Double.self, forKey: .grade)
        gradeSource = try c.decodeIfPresent(String.self, forKey: .gradeSource)
        previousGrade = grade == nil ? try c.decodeIfPresent(Double.self, forKey: .previousGrade) : nil
        captureSubmissionID = try c.decodeIfPresent(String.self, forKey: .captureSubmissionID)
        deletedAt = try c.decodeIfPresent(String.self, forKey: .deletedAt)
    }
}

/// The account's collection, read whole: the comics it has and, apart, its wantlist (state "wishlist").
public struct CollectionSnapshot: Sendable, Equatable {
    public let owned: [CollectionItem]
    public let wanted: [CollectionItem]
}

/// The served grade ladder (GET /grading-pipeline/grade-scale): each rung's name and short code.
public struct GradeScale: Decodable, Sendable, Equatable {
    public struct Rung: Decodable, Sendable, Equatable {
        public let grade: Double
        public let gradeStr: String
        public let label: String
        public let short: String
        enum CodingKeys: String, CodingKey { case grade, gradeStr = "grade_str", label, short }
    }
    public let rungs: [Rung]
    /// The highest rung at or below the grade (Android's `labelFor`, the wire contract): a grade between rungs
    /// takes the rung below. Nil under the lowest rung or for something that is not a number.
    public func rung(for grade: String) -> Rung? {
        guard let value = Double(grade) else { return nil }
        return rungs.filter { $0.grade <= value + 0.0001 }.max { $0.grade < $1.grade }
    }
}

/// The capture archive, results, History and collection calls (alpha plan M5.2-5.4), against the routes Android
/// calls (mobile/wire_contract_v1.md). Each signed-in call gets a current token from `bearer`.
public struct CaptureAPI: Sendable {
    let base: URL
    let http: any HTTPClient
    let bearer: @Sendable () async throws -> String

    public init(base: URL, http: any HTTPClient, bearer: @escaping @Sendable () async throws -> String) {
        self.base = base; self.http = http; self.bearer = bearer
    }

    /// The plans offered for capture: served, capture-enabled and not deprecated. The phone never guesses one.
    public func offeredPlans() async throws -> [ServedPlan] {
        struct Listed: Decodable {
            let deprecated: Bool?
            let capture_api_enabled: Bool?
        }
        let fallback = "The capture plans could not be loaded."
        let data = try await Wire.call(http, try Wire.request(base, "grading-pipeline/slot-plans"), fallback: fallback)
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let plans = object["plans"] as? [[String: Any]] else { throw APIRefusal(status: nil, message: fallback) }
        return plans.compactMap { plan in
            guard (plan["deprecated"] as? Bool) != true, (plan["capture_api_enabled"] as? Bool) == true,
                  let raw = try? JSONSerialization.data(withJSONObject: plan),
                  let served = try? JSONDecoder().decode(ServedPlan.self, from: raw),
                  (try? served.validate()) != nil
            else { return nil }
            return served
        }
    }

    public func job(_ jobID: String) async throws -> JobStatus {
        try await get("capture-submissions/jobs/\(jobID)", JobStatus.self, fallback: "The grading progress could not be loaded.")
    }

    public func history(cursor: String?) async throws -> HistoryPage {
        var query = [URLQueryItem(name: "state", value: "all"), URLQueryItem(name: "order", value: "newest"),
                     URLQueryItem(name: "limit", value: "30")]
        if let cursor { query.append(URLQueryItem(name: "cursor", value: cursor)) }
        return try await get("capture-submissions/audit-queue", HistoryPage.self, query: query,
                             fallback: "Your comics could not be loaded.")
    }

    /// Where the comic stands. A completed audit is locked into its grade here, once, as the web does when a
    /// result is opened; the server makes a second ask harmless.
    public func result(_ submissionID: String) async throws -> CaptureResult {
        let fallback = "The result could not be loaded."
        let read = try await get("capture-submissions/\(submissionID)/result", CaptureResult.self, fallback: fallback)
        guard read.state == "needs_lock" else { return read }
        let request = try Wire.request(base, "capture-submissions/\(submissionID)/result", method: "POST", bearer: try await bearer())
        return try Wire.decode(CaptureResult.self, try await Wire.call(http, request, fallback: fallback), fallback: fallback)
    }

    /// The whole collection, every page of the change feed from the start; deleted rows are left out.
    public func collection() async throws -> CollectionSnapshot {
        struct Page: Decodable { let items: [CollectionItem]; let cursor: Int; let has_more: Bool? }
        var cursor = 0
        var rows: [String: CollectionItem] = [:]
        var order: [String] = []
        for _ in 0..<200 {
            let page = try await get("api/collection/changes", Page.self,
                                     query: [URLQueryItem(name: "cursor", value: String(cursor)), URLQueryItem(name: "limit", value: "500")],
                                     fallback: "Your collection could not be loaded.")
            for item in page.items {
                if rows[item.id] == nil { order.append(item.id) }
                rows[item.id] = item
            }
            guard page.has_more == true, page.cursor > cursor else { break }
            cursor = page.cursor
        }
        let live = order.compactMap { rows[$0] }.filter { $0.deletedAt == nil }
        return CollectionSnapshot(owned: live.filter { $0.state != "wishlist" }, wanted: live.filter { $0.state == "wishlist" })
    }

    /// Best-effort display data, cacheable; the grade is printed alone until it is had.
    public func gradeScale() async throws -> GradeScale {
        let fallback = "The grade scale could not be loaded."
        let data = try await Wire.call(http, try Wire.request(base, "grading-pipeline/grade-scale"), fallback: fallback)
        return try Wire.decode(GradeScale.self, data, fallback: fallback)
    }

    private func get<T: Decodable>(_ path: String, _ type: T.Type, query: [URLQueryItem] = [], fallback: String) async throws -> T {
        let request = try Wire.request(base, path, query: query, bearer: try await bearer())
        return try Wire.decode(type, try await Wire.call(http, request, fallback: fallback), fallback: fallback)
    }
}

/// The upright lines Android adds under the served guide for the flat cover shots (UprightGuide.kt): covers
/// upright, spine on the left for the front and on the right for the back, as the server's spine rules assume.
public enum UprightGuide {
    public static func line(slotID: String) -> String? {
        switch slotID {
        case "front_flat": return "Hold the book upright, spine on the left"
        case "back_flat": return "Hold the book upright, spine on the right"
        default: return nil
        }
    }
}

/// Where a comic in History is, in words (Android's `where`, plus `locked_in`). History's states are the audit
/// queue's (`capture_audit_queue.py`), not the result route's; a locked grade is shown beside it as a badge.
public enum HistoryWords {
    public static func `where`(_ item: HistoryItem) -> String {
        switch item.state {
        case "locked_in", "completed": return item.grade != nil ? "Graded after your audit" : "Audit complete"
        case "in_review": return "Audit in progress: \(item.reviewed ?? 0) of \(item.total ?? 0) checked"
        case "ready": return "Waiting for your audit"
        case "processing": return "Being assessed"
        case "needs_attention":
            if let message = item.failure?.message, !message.isEmpty { return message }
            return "Needs attention"
        case "uploading": return "Not fully uploaded"
        default: return "Open it to see where it is"
        }
    }
}

/// GET /capture-submissions/{id}/review: the review the web's audit edits, its guide and each view's cover outline.
/// `cases` stay JSON so every field the phone does not change goes back as it came.
public struct AuditReview: @unchecked Sendable {
    public let submissionID: String
    public let jobID: String
    public let version: Int
    /// "ready" (never opened), "in_review" or "completed".
    public let state: String
    public let cases: [[String: Any]]
    public let selectedCaseID: String?
    public let reviewEverything: Bool
    public let activeSeconds: Int?
    public let guide: AuditGuide?
    public let coverOutlines: [String: [[Double]]]

    init(json: [String: Any]) throws {
        guard let submission = json["submission_id"] as? String, let job = json["job_id"] as? String,
              let cases = json["cases"] as? [[String: Any]] else { throw APIRefusal(status: nil, message: "The audit could not be read.") }
        submissionID = submission
        jobID = job
        version = (json["version"] as? NSNumber)?.intValue ?? 0
        state = json["state"] as? String ?? "ready"
        self.cases = cases
        selectedCaseID = json["selected_case_id"] as? String
        reviewEverything = json["review_everything"] as? Bool ?? false
        activeSeconds = (json["active_seconds"] as? NSNumber)?.intValue
        guide = (json["guide"]).flatMap { try? JSONSerialization.data(withJSONObject: $0) }.flatMap { try? JSONDecoder().decode(AuditGuide.self, from: $0) }
        var outlines: [String: [[Double]]] = [:]
        for (key, value) in json["cover_outlines"] as? [String: Any] ?? [:] {
            outlines[key] = (value as? [Any] ?? []).map { AuditBox.numbers($0) }
        }
        coverOutlines = outlines
    }
}

/// One save of the whole review (PUT /capture-submissions/{id}/review). The same mutation id is sent again when an
/// answer was lost, so the server takes it once.
public struct ReviewSave: @unchecked Sendable {
    public let version: Int
    public let jobID: String
    public let mutationID: UUID
    public let cases: [[String: Any]]
    public let selectedCaseID: String?
    public let completed: Bool
    public let activeSeconds: Int?
    public let reviewEverything: Bool
    public init(version: Int, jobID: String, mutationID: UUID, cases: [[String: Any]], selectedCaseID: String?, completed: Bool,
                activeSeconds: Int?, reviewEverything: Bool = false) {
        self.reviewEverything = reviewEverything
        self.version = version; self.jobID = jobID; self.mutationID = mutationID; self.cases = cases
        self.selectedCaseID = selectedCaseID; self.completed = completed; self.activeSeconds = activeSeconds
    }
}

extension CaptureAPI {
    public func review(_ submissionID: String) async throws -> AuditReview {
        let fallback = "The audit could not be opened."
        let data = try await Wire.call(http, try Wire.request(base, "capture-submissions/\(submissionID)/review", bearer: try await bearer()),
                                       fallback: fallback)
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { throw APIRefusal(status: nil, message: fallback) }
        return try AuditReview(json: json)
    }

    public func saveReview(_ submissionID: String, _ save: ReviewSave) async throws -> AuditReview {
        let fallback = "Your answers were not saved. They are kept on this phone; try again."
        var body: [String: Any] = [
            "version": save.version, "job_id": save.jobID, "mutation_id": save.mutationID.uuidString.lowercased(),
            "cases": save.cases, "review_everything": save.reviewEverything, "state": save.completed ? "completed" : "in_review", "editor": "guided",
        ]
        body["selected_case_id"] = save.selectedCaseID ?? NSNull()
        if let seconds = save.activeSeconds { body["active_seconds"] = seconds }
        var request = try Wire.request(base, "capture-submissions/\(submissionID)/review", method: "PUT", bearer: try await bearer(), json: body)
        request.timeoutInterval = 60
        let data = try await Wire.call(http, request, fallback: fallback)
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { throw APIRefusal(status: nil, message: fallback) }
        return try AuditReview(json: json)
    }

    /// An archived photo of the comic, from a review's `capture_asset:{submission}:{asset}` pointer.
    public func photo(_ uri: String) async throws -> Data {
        let parts = uri.split(separator: ":", omittingEmptySubsequences: false)
        guard parts.count == 3, parts[0] == "capture_asset", !parts[1].isEmpty, !parts[2].isEmpty,
              (parts[1] + parts[2]).allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" })
        else { throw APIRefusal(status: nil, message: "This photo is not one of your captures.") }
        var request = try Wire.request(base, "capture-submissions/\(parts[1])/assets/\(parts[2])", bearer: try await bearer())
        request.setValue("image/*", forHTTPHeaderField: "Accept")
        request.timeoutInterval = 60
        return try await Wire.call(http, request, fallback: "The photo could not be loaded.")
    }
}
