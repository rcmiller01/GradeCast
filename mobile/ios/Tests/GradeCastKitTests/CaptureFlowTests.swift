import Foundation
import XCTest
@testable import GradeCastKit
import SuppliedPhotoUpload

private func plan(_ name: String, deprecated: Bool = false, enabled: Bool = true) -> [String: Any] {
    ["name": name, "version": 1, "deprecated": deprecated, "capture_api_enabled": enabled,
     "capture_submission_required_slots": ["front_flat"],
     "slots": [["id": "front_flat", "archetype": "flat", "order": 1, "required_for_capture": true,
                "required_for_finalization": true, "guide_text_key": "guide.front_flat",
                "guide": ["key": "guide.front_flat", "title": "Front cover, straight on", "body": "Lay the book flat."]]]]
}

private func api(_ http: FakeHTTP) -> CaptureAPI {
    CaptureAPI(base: apiBase, http: http, bearer: { "tok" })
}

/// Alpha plan M5.2-5.4: the served plans, job progress, History, the result, the collection and the wantlist,
/// from the same routes Android calls (mobile/wire_contract_v1.md, "Routes the Android app calls").
final class CaptureAPITests: XCTestCase {
    /// As on Android: only plans the server marks capture-enabled and not deprecated are offered; none is guessed.
    func testOffersOnlyEnabledPlansThatAreNotDeprecated() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/grading-pipeline/slot-plans", json: ["plans": [
            plan("audit_single_v1", enabled: false), plan("five_view_acquisition_v1"),
            plan("raw_premium_v1", deprecated: true), plan("raw_premium_v2")]])
        let offered = try await api(http).offeredPlans()
        XCTAssertEqual(offered.map(\.name), ["five_view_acquisition_v1", "raw_premium_v2"])
        XCTAssertEqual(offered.first?.slots.first?.guide.title, "Front cover, straight on")
    }

    func testJobProgressShowsTheServersOwnWordsAndCarriesTheSubmission() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/capture-submissions/jobs/job-1", json: [
            "job_id": "job-1", "comic_id": "c", "status": "processing", "progress": 0.4,
            "message": "Looking for defects", "submission_id": "sub-1"])
        let job = try await api(http).job("job-1")
        XCTAssertEqual(job.status, "processing")
        XCTAssertEqual(job.message, "Looking for defects")
        XCTAssertEqual(job.progress, 0.4, accuracy: 0.001)
        XCTAssertEqual(job.submissionID, "sub-1")
        XCTAssertFalse(job.finished)
        XCTAssertEqual(http.last("/capture-submissions/jobs/job-1")?.headers["Authorization"], "Bearer tok")
    }

    func testHistoryAsksForEveryComicNewestFirstAndPages() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/capture-submissions/audit-queue", json: [
            "items": [["submission_id": "s1", "state": "ready", "title": "X-Men #241", "grade": "6.0", "reviewed": 3, "total": 3],
                      ["submission_id": "s2", "state": "processing"]],
            "next_cursor": "c2"])
        let page = try await api(http).history(cursor: "c1")
        XCTAssertEqual(page.items.map(\.submissionID), ["s1", "s2"])
        XCTAssertEqual(page.items.first?.grade, "6.0")
        XCTAssertEqual(page.nextCursor, "c2")
        let query = http.last("/capture-submissions/audit-queue")?.query ?? ""
        XCTAssertTrue(query.contains("state=all") && query.contains("order=newest") && query.contains("cursor=c1"), query)
    }

    /// A completed audit is locked into its grade when the result is opened, as the web and Android do.
    func testAResultWaitingForItsLockIsLockedOnOpening() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/capture-submissions/s1/result", json: ["submission_id": "s1", "state": "needs_lock"])
        http.answer("POST", "/capture-submissions/s1/result", json: [
            "submission_id": "s1", "state": "ready", "grade": "6.0", "title": "X-Men #241",
            "identity": ["name": "Uncanny X-Men #241", "source": "you"],
            "cost": ["paid_by": "you", "cost_usd": 0.97, "calls": 41]])
        let result = try await api(http).result("s1")
        XCTAssertEqual(result.state, "ready")
        XCTAssertEqual(result.grade, "6.0")
        XCTAssertEqual(result.name, "Uncanny X-Men #241")
        XCTAssertEqual(result.cost?.costUSD, 0.97)
        XCTAssertEqual(http.sent.filter { $0.path == "/capture-submissions/s1/result" }.map(\.method), ["GET", "POST"])
    }

    func testAResultNotYetAuditedIsNotLockedAndHasNoGrade() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/capture-submissions/s1/result", json: ["submission_id": "s1", "state": "needs_audit", "reviewed": 2, "total": 9])
        let result = try await api(http).result("s1")
        XCTAssertNil(result.grade)
        XCTAssertEqual(result.reviewed, 2)
        XCTAssertEqual(http.sent.filter { $0.method == "POST" }.count, 0)
    }

    /// The wantlist is the collection's rows in the state "wishlist" (plan decision 2.5); deleted rows are not shown.
    func testCollectionReadsEveryPageAndSplitsTheWantlist() async throws {
        let http = FakeHTTP()
        let row: (String, String, String?) -> [String: Any] = { id, state, deleted in
            var value: [String: Any] = ["id": id, "title": "Comic \(id)", "issue_number": "1", "state": state, "change_seq": 1]
            if let deleted { value["deleted_at"] = deleted }
            return value
        }
        http.answer("GET", "/api/collection/changes", json: [
            "items": [row("a", "owned", nil), row("b", "wishlist", nil), row("c", "owned", "2026-11-01T00:00:00Z")],
            "purged": [], "cursor": 7, "has_more": false])
        let collection = try await api(http).collection()
        XCTAssertEqual(collection.owned.map(\.id), ["a"])
        XCTAssertEqual(collection.wanted.map(\.id), ["b"])
        XCTAssertTrue(http.last("/api/collection/changes")?.query?.contains("cursor=0") == true)
    }

    func testGradeScaleGivesTheShortCodeServed() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/grading-pipeline/grade-scale", json: ["version": "1", "rungs": [
            ["grade": 9.4, "grade_str": "9.4", "label": "Near Mint", "short": "NM"],
            ["grade": 6.0, "grade_str": "6.0", "label": "Fine", "short": "FN"]]])
        let scale = try await api(http).gradeScale()
        XCTAssertEqual(scale.rung(for: "6.0")?.short, "FN")
        // As Android and the wire contract: a grade between rungs takes the rung below (live locked grades of
        // 5.5 and 1.5 are not on the ladder, seen 15 Nov); under the lowest rung there is none.
        XCTAssertEqual(scale.rung(for: "7.0")?.short, "FN")
        XCTAssertEqual(scale.rung(for: "9.6")?.short, "NM")
        XCTAssertNil(scale.rung(for: "5.5"))
        XCTAssertNil(scale.rung(for: "not a grade"))
    }

    func testAnExpiredSignInIsSaidPlainly() async {
        let http = FakeHTTP()
        http.answer("GET", "/capture-submissions/audit-queue", status: 401, json: ["detail": "Not authenticated"])
        do { _ = try await api(http).history(cursor: nil); XCTFail("expected a refusal") }
        catch let refusal as APIRefusal { XCTAssertEqual(refusal.status, 401) }
        catch { XCTFail("\(error)") }
    }
}

final class UprightGuideTests: XCTestCase {
    /// The same upright lines as Android's CAPTURE_UPRIGHT_GUIDE (ui/capture/UprightGuide.kt).
    func testFlatCoversGetTheUprightLineAndOtherViewsDoNot() {
        XCTAssertEqual(UprightGuide.line(slotID: "front_flat"), "Hold the book upright, spine on the left")
        XCTAssertEqual(UprightGuide.line(slotID: "back_flat"), "Hold the book upright, spine on the right")
        XCTAssertNil(UprightGuide.line(slotID: "front_angled"))
        XCTAssertNil(UprightGuide.line(slotID: "centerfold"))
    }
}

/// Alpha plan M5.3: the upload module's transport over an ordinary session, for while the app is open.
final class ForegroundUploadTransportTests: XCTestCase {
    func testSendsTheBodyFileWithItsTypeAndTheBearer() async throws {
        let http = FakeHTTP()
        http.answer("POST", "/capture-submissions", json: ["ok": true])
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try Data(#"{"a":1}"#.utf8).write(to: file)
        defer { try? FileManager.default.removeItem(at: file) }
        let transport = ForegroundUploadTransport(http: http)
        let response = try await transport.send(UploadRequest(operationID: "op", url: apiBase.appendingPathComponent("capture-submissions"),
                                                              method: "POST", bodyFile: file, contentType: "application/json"), bearer: "tok")
        XCTAssertEqual(response.status, 200)
        let sent = try XCTUnwrap(http.last("/capture-submissions"))
        XCTAssertEqual(sent.headers["Authorization"], "Bearer tok")
        XCTAssertEqual(sent.headers["Content-Type"], "application/json")
        XCTAssertEqual(sent.body?["a"] as? Int, 1)
    }

    func testANetworkDropIsAnInterruptionTheCoordinatorCanResume() async {
        let http = FakeHTTP()
        http.offline = true
        let transport = ForegroundUploadTransport(http: http)
        do {
            _ = try await transport.send(UploadRequest(operationID: "op", url: apiBase.appendingPathComponent("capture-submissions"), method: "GET"), bearer: "tok")
            XCTFail("expected an interruption")
        } catch { XCTAssertEqual(error as? UploadFailure, .networkInterrupted) }
    }
}

/// Seen 15 Nov on a live grade sent from the simulator: the job's message was the internal stage code
/// "materializing_uploads". Phase words come from the server only; a bare code is not shown.
final class JobWordsTests: XCTestCase {
    private func job(_ message: String?) throws -> JobStatus {
        var json: [String: Any] = ["job_id": "j", "status": "processing", "progress": 0.15]
        if let message { json["message"] = message }
        return try JSONDecoder().decode(JobStatus.self, from: JSONSerialization.data(withJSONObject: json))
    }

    func testAStageCodeIsNotShownButServedWordsAre() throws {
        XCTAssertNil(try job("materializing_uploads").shownMessage)
        XCTAssertNil(try job("vlm_judge").shownMessage)
        XCTAssertNil(try job("  ").shownMessage)
        XCTAssertNil(try job(nil).shownMessage)
        XCTAssertEqual(try job("Looking for defects").shownMessage, "Looking for defects")
        XCTAssertEqual(try job("Checking photos…").shownMessage, "Checking photos…")
    }
}
