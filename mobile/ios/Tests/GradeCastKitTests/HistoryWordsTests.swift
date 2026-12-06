import Foundation
import XCTest
@testable import GradeCastKit

/// History's states are the audit queue's (`capture_audit_queue.py` state_expr), not the result route's.
/// Found 15 Nov with Robert's account: locked comics read "Open on the web".
final class HistoryWordsTests: XCTestCase {
    private func item(_ state: String, grade: String? = nil, reviewed: Int? = nil, total: Int? = nil,
                      failure: String? = nil) throws -> HistoryItem {
        var json: [String: Any] = ["submission_id": "s", "state": state]
        if let grade { json["grade"] = grade }
        if let reviewed { json["reviewed"] = reviewed }
        if let total { json["total"] = total }
        if let failure { json["failure"] = ["code": "x", "message": failure] }
        return try JSONDecoder().decode(HistoryItem.self, from: JSONSerialization.data(withJSONObject: json))
    }

    func testEveryAuditQueueStateHasItsWords() throws {
        XCTAssertEqual(HistoryWords.where(try item("locked_in", grade: "5.5")), "Graded after your audit")
        XCTAssertEqual(HistoryWords.where(try item("completed", grade: "5.5")), "Graded after your audit")
        XCTAssertEqual(HistoryWords.where(try item("completed")), "Audit complete")
        XCTAssertEqual(HistoryWords.where(try item("in_review", reviewed: 3, total: 9)), "Audit in progress: 3 of 9 checked")
        XCTAssertEqual(HistoryWords.where(try item("ready")), "Waiting for your audit")
        XCTAssertEqual(HistoryWords.where(try item("processing")), "Being assessed")
        XCTAssertEqual(HistoryWords.where(try item("needs_attention", failure: "Retake the back cover")), "Retake the back cover")
        XCTAssertEqual(HistoryWords.where(try item("needs_attention")), "Needs attention")
        XCTAssertEqual(HistoryWords.where(try item("uploading")), "Not fully uploaded")
        XCTAssertEqual(HistoryWords.where(try item("something_new")), "Open it to see where it is")
    }
}
