import Foundation
import XCTest
@testable import GradeCastKit

/// The guided audit on the iPhone (Robert, 15 Nov: "add the new guided audit to the iphone app"), ported from
/// the web's `impressable-pwa/src/utils/guidedAudit.ts` and `routes/GuidedAudit.tsx`. The review is the same
/// one the web edits (GET/PUT /capture-submissions/{id}/review), so every field the phone does not change is
/// sent back as it came, and every decision carries the audit-log event the server counts as a human answer.

private func box(_ id: String, family: String = "corner_wear", status: String = "needs_review", bbox: [Double] = [100, 100, 200, 200],
                 auto: Bool = false, spot: Bool = false, extra: [String: Any] = [:]) -> [String: Any] {
    var value: [String: Any] = [
        "id": id, "family": family, "originalFamily": family, "bbox": bbox, "originalBbox": bbox, "status": status,
        "originalStatus": status, "source": "model", "reviewerNote": "", "vlmNotes": "",
        "vlm": ["model": "m", "mode": "combined", "parsed": true,
                "evidence": ["audit_auto_resolved": auto, "qa_sample": spot]],
    ]
    extra.forEach { value[$0.key] = $0.value }
    return value
}

private func auditCase(_ id: String, view: String, _ proposals: [[String: Any]]) -> [String: Any] {
    ["id": id, "view": view, "imageUrl": "capture_asset:sub-1:asset-\(view)", "submittedCoverImageUri": "capture_asset:sub-1:asset-\(view)",
     "sourceModels": ["vlm": "m", "policy_version": "p1"], "pipelineVersion": "p1", "proposals": proposals, "auditLog": [],
     "someFieldThePhoneDoesNotKnow": ["kept": true]]
}

private let guideJSON: [String: Any] = [
    "version": "audit_guide_v1", "bands": ["Trace", "Minor", "Moderate", "Major", "Severe"],
    "check_by_eye": ["stains", "foxing"], "offered": ["corner_wear", "spine_issue", "detached_cover", "tear_chip"],
    "kinds": [
        "corner_wear": ["label": "Corner wear", "measured_by": "size", "descriptions": ["a", "b", "c", "d", "e"], "asks_colour_break": false],
        "spine_issue": ["label": "Spine damage", "measured_by": "count", "descriptions": ["a", "b", "c", "d", "e"],
                        "asks_colour_break": true, "count_bands": [2, 5, 10, 20]],
        "missing_piece": ["label": "Missing piece", "band_state": "sized_piece", "guidance": "Measure the missing paper.",
                          "states": [["id": "third_of_cover", "label": "A third of this cover"]]],
        "spine_split": ["label": "Spine split", "band_state": "partial_split",
                        "states": [["id": "through", "label": "Split end to end"]]],
        "detached_cover": ["label": "Detached cover", "measured_by": "state", "asks_colour_break": false,
                           "states": [["id": "one_staple", "label": "Off one staple"], ["id": "detached", "label": "Fully off"]]],
        "tear_chip": ["label": "Tear or chip", "measured_by": "size", "descriptions": ["a", "b", "c", "d", "e"], "asks_colour_break": true],
    ],
]

private func guide() throws -> AuditGuide {
    try JSONDecoder().decode(AuditGuide.self, from: JSONSerialization.data(withJSONObject: guideJSON))
}

final class GuidedAuditQueueTests: XCTestCase {
    func testResumeAndNextSkipSettledButRequireSpotChecks() throws {
        let done = (0..<109).map { box("done\($0)", status: "accepted", extra: ["severityBand": 1]) }
        let draft = AuditDraft(cases: [auditCase("front", view: "front_flat", done + [
            box("last", status: "accepted", auto: true, spot: true, extra: ["severityBand": 3])])], guide: try guide())
        let queue = draft.buildQueue()
        XCTAssertEqual(draft.nextWaiting(queue: queue), 109)
        draft.keep(caseID: "front", proposalID: "last")
        XCTAssertNil(draft.nextWaiting(queue: queue, after: 109))
        XCTAssertTrue(draft.box(caseID: "front", proposalID: "last")?.humanVerified == true)
        draft.turnDown(caseID: "front", proposalID: "done13", reason: "other")
        XCTAssertEqual(draft.nextWaiting(queue: queue, after: 109), 13)
        XCTAssertEqual(queue.count, 110)
    }

    func testResumeDoesNotCancelReviewEverything() throws {
        let cases = [auditCase("front", view: "front_flat", [box("auto", status: "accepted", auto: true, extra: ["severityBand": 2])])]
        let draft = AuditDraft(cases: cases, guide: try guide(), reviewEverything: true)
        XCTAssertEqual(draft.nextWaiting(queue: draft.buildQueue()), 0)
        draft.keep(caseID: "front", proposalID: "auto")
        XCTAssertNil(draft.nextWaiting(queue: draft.buildQueue()))
    }
    /// Doubtful boxes first, then by photo (front, back, angled, centerfold), then top to bottom; a box the first pass
    /// settled is asked only when it is a spot check.
    func testTheQueueOrderMatchesTheWeb() throws {
        let draft = AuditDraft(cases: [
            auditCase("back", view: "back_flat", [box("b1", status: "pending", bbox: [10, 50, 20, 60]), box("b2", status: "needs_review", bbox: [10, 400, 20, 410])]),
            auditCase("front", view: "front_flat", [box("f1", status: "pending", bbox: [10, 300, 20, 310]),
                                                    box("f2", status: "pending", bbox: [10, 100, 20, 110]),
                                                    box("auto", status: "accepted", auto: true),
                                                    box("spot", status: "accepted", bbox: [10, 900, 20, 910], auto: true, spot: true)]),
        ], guide: try guide())
        let queue = draft.buildQueue()
        XCTAssertEqual(queue.map(\.proposalID), ["b2", "f2", "f1", "b1", "spot"])
        XCTAssertEqual(queue.first?.doubtful, true)
        XCTAssertEqual(draft.automaticCount, 1)
    }

    func testWhereOnCoverInWords() {
        XCTAssertEqual(AuditWords.whereOnCover([0, 0, 100, 100]), "Top left")
        XCTAssertEqual(AuditWords.whereOnCover([450, 450, 550, 550]), "Center")
        XCTAssertEqual(AuditWords.whereOnCover([900, 400, 1000, 600]), "Middle right")
        XCTAssertEqual(AuditWords.whereOnCover([400, 900, 600, 1000]), "Bottom center")
    }

    func testBandFromCount() {
        XCTAssertEqual(AuditWords.bandFromCount(1, bounds: [2, 5, 10, 20]), 1)
        XCTAssertEqual(AuditWords.bandFromCount(3, bounds: [2, 5, 10, 20]), 2)
        XCTAssertEqual(AuditWords.bandFromCount(20, bounds: [2, 5, 10, 20]), 4)
        XCTAssertEqual(AuditWords.bandFromCount(21, bounds: [2, 5, 10, 20]), 5)
    }
}

final class GuidedAuditAnswerTests: XCTestCase {
    private func draft() throws -> AuditDraft {
        AuditDraft(cases: [auditCase("front", view: "front_flat", [
            box("a", extra: ["polygon": [[100, 100], [200, 100], [200, 200]]]), box("b"),
            box("c", family: "spine_issue"), box("d", family: "detached_cover")])], guide: try guide())
    }

    func testKeepingABoxRecordsAHumanEventAndNeedsABandToBeSettled() throws {
        let draft = try draft()
        draft.keep(caseID: "front", proposalID: "a")
        let kept = try XCTUnwrap(draft.box(caseID: "front", proposalID: "a"))
        XCTAssertEqual(kept.status, "accepted")
        XCTAssertFalse(draft.isSettled(caseID: "front", proposalID: "a"), "an accepted box needs a band")
        draft.setSeverity(caseID: "front", proposalID: "a", band: 2)
        XCTAssertTrue(draft.isSettled(caseID: "front", proposalID: "a"))
        let log = draft.auditLog(caseID: "front")
        XCTAssertEqual(log.map { $0["event_type"] as? String }, ["severity_changed", "proposal_accepted"], "newest first, as the web")
        let event = log[1]
        XCTAssertEqual(event["proposal_id"] as? String, "a")
        XCTAssertEqual(event["audit_session_id"] as? String, "front")
        XCTAssertEqual(event["view"] as? String, "front_flat")
        XCTAssertEqual((event["after"] as? [String: Any])?["status"] as? String, "accepted")
        XCTAssertEqual((event["before"] as? [String: Any])?["status"] as? String, "needs_review")
        XCTAssertEqual(event["client_sequence"] as? Int, 1)
        XCTAssertEqual(log[0]["client_sequence"] as? Int, 2)
        XCTAssertEqual(event["online_state"] as? String, "online")
        XCTAssertEqual((event["source_models"] as? [String: Any])?["policy_version"] as? String, "p1")
        XCTAssertNotNil(event["created_at_client"] as? String)
        XCTAssertEqual((event["display"] as? [String: Any])?["action"] as? String, "Proposal Accepted")
        XCTAssertEqual(kept.humanVerified, true)
    }

    func testTurningDownNeedsAReasonAndOtherNeedsWords() throws {
        let draft = try draft()
        draft.turnDown(caseID: "front", proposalID: "b", reason: "artwork")
        XCTAssertTrue(draft.isSettled(caseID: "front", proposalID: "b"))
        draft.turnDown(caseID: "front", proposalID: "b", reason: "other")
        XCTAssertFalse(draft.isSettled(caseID: "front", proposalID: "b"))
        draft.setNote(caseID: "front", proposalID: "b", note: "a sticker")
        XCTAssertTrue(draft.isSettled(caseID: "front", proposalID: "b"))
    }

    /// The server takes a duplicate only linked to a kept box in the same photo.
    func testADuplicateIsSettledOnlyWhenLinkedToAKeptBox() throws {
        let draft = try draft()
        draft.turnDown(caseID: "front", proposalID: "b", reason: "rejected_duplicate")
        XCTAssertEqual(draft.box(caseID: "front", proposalID: "b")?.duplicateResolution, "needs_canonical")
        XCTAssertEqual(draft.duplicateTargets(caseID: "front", proposalID: "b").map(\.id), [])
        draft.keep(caseID: "front", proposalID: "a")
        draft.setSeverity(caseID: "front", proposalID: "a", band: 1)
        XCTAssertEqual(draft.duplicateTargets(caseID: "front", proposalID: "b").map(\.id), ["a"])
        draft.sameAs(caseID: "front", proposalID: "b", otherID: "a")
        XCTAssertTrue(draft.isSettled(caseID: "front", proposalID: "b"))
        // The box it pointed to is turned down later: the link no longer counts.
        draft.turnDown(caseID: "front", proposalID: "a", reason: "artwork")
        XCTAssertFalse(draft.isSettled(caseID: "front", proposalID: "b"))
        // Keeping a turned-down duplicate forgets its link.
        draft.keep(caseID: "front", proposalID: "b")
        let kept = try XCTUnwrap(draft.box(caseID: "front", proposalID: "b"))
        XCTAssertNil(kept.duplicateResolution)
        XCTAssertNil(kept.rejectionReason)
    }

    /// Spine damage is counted: the band comes from the count, the tester is not asked for one.
    func testACountedKindTakesItsBandFromTheCount() throws {
        let draft = try draft()
        draft.keep(caseID: "front", proposalID: "c")
        XCTAssertNil(draft.box(caseID: "front", proposalID: "c")?.severityBand)
        XCTAssertFalse(draft.isSettled(caseID: "front", proposalID: "c"))
        draft.setCount(caseID: "front", proposalID: "c", count: 7)
        XCTAssertEqual(draft.box(caseID: "front", proposalID: "c")?.severityBand, 3)
        XCTAssertTrue(draft.isSettled(caseID: "front", proposalID: "c"))
        draft.setCount(caseID: "front", proposalID: "c", count: 99)
        XCTAssertEqual(draft.box(caseID: "front", proposalID: "c")?.defectCount, 50, "never more than 50")
        draft.setColorBreak(caseID: "front", proposalID: "c", value: .no)
        let change = try XCTUnwrap(draft.auditLog(caseID: "front").first?["after"] as? [String: Any])
        XCTAssertEqual(change["defect_count"] as? Int, 50)
        XCTAssertEqual(change["color_break"] as? Bool, false)
    }

    func testBookLevelPageChoiceSurvivesResume() throws {
        let draft = AuditDraft(cases: [auditCase("f", view: "front_flat", []), auditCase("b", view: "back_flat", [])], guide: try guide())
        draft.setPageCondition("slightly_brittle")
        let resumed = AuditDraft(cases: draft.cases, guide: try guide())
        XCTAssertEqual(resumed.pageCondition, "slightly_brittle")
        for id in ["f", "b"] {
            let event = try XCTUnwrap(resumed.auditLog(caseID: id).first)
            XCTAssertEqual(event["event_type"] as? String, "page_color_changed")
            XCTAssertEqual(event["page_color"] as? String, "slightly_brittle")
            XCTAssertTrue(event["proposal_id"] is NSNull)
        }
    }

    func testRetypingAndChoosingAnExtentNeverReuseAnOldAnswer() throws {
        let draft = try draft()
        draft.keep(caseID: "front", proposalID: "a")
        draft.setSeverity(caseID: "front", proposalID: "a", band: 4)
        for (family, marker, complete) in [("missing_piece", "sized_piece", "third_of_cover"),
                                            ("spine_split", "partial_split", "through")] {
            draft.setFamily(caseID: "front", proposalID: "a", family: family)
            XCTAssertFalse(draft.isSettled(caseID: "front", proposalID: "a"))
            draft.setSeverity(caseID: "front", proposalID: "a", band: 1)
            XCTAssertEqual(draft.box(caseID: "front", proposalID: "a")?.attachmentState, marker)
            draft.setAttachment(caseID: "front", proposalID: "a", state: complete)
            XCTAssertEqual(draft.box(caseID: "front", proposalID: "a")?.severityBand, 5)
            XCTAssertEqual((draft.auditLog(caseID: "front").first?["after"] as? [String: Any])?["attachment_state"] as? String, complete)
            draft.setSeverity(caseID: "front", proposalID: "a", band: 5)
            XCTAssertEqual(draft.box(caseID: "front", proposalID: "a")?.attachmentState, marker)
        }
        draft.setFamily(caseID: "front", proposalID: "a", family: "detached_cover")
        XCTAssertFalse(draft.isSettled(caseID: "front", proposalID: "a"))
        draft.setAttachment(caseID: "front", proposalID: "a", state: "detached")
        XCTAssertTrue(draft.isSettled(caseID: "front", proposalID: "a"))
        XCTAssertNil(draft.box(caseID: "front", proposalID: "a")?.severityBand)
    }

    func testAutomaticStructuralKeepRequiresHumanSize() throws {
        let draft = AuditDraft(cases: [auditCase("front", view: "front_flat", [
            box("old", family: "missing_piece", status: "accepted", auto: true, extra: ["severityBand": 5]),
        ])], guide: try guide())
        XCTAssertEqual(draft.buildQueue().count, 1)
        XCTAssertFalse(draft.isSettled(caseID: "front", proposalID: "old"))
    }

    func testADetachedCoverNeedsHowFarOff() throws {
        let draft = try draft()
        draft.keep(caseID: "front", proposalID: "d")
        XCTAssertFalse(draft.isSettled(caseID: "front", proposalID: "d"))
        draft.setAttachment(caseID: "front", proposalID: "d", state: "one_staple")
        XCTAssertTrue(draft.isSettled(caseID: "front", proposalID: "d"))
    }

    func testColourBreakHasThreeAnswersAndNotSureIsNull() throws {
        let draft = try draft()
        XCTAssertEqual(draft.box(caseID: "front", proposalID: "a")?.colorBreak, .unanswered)
        draft.setColorBreak(caseID: "front", proposalID: "a", value: .notSure)
        XCTAssertEqual(draft.box(caseID: "front", proposalID: "a")?.colorBreak, .notSure)
        let raw = try XCTUnwrap(draft.cases.first?["proposals"] as? [[String: Any]])
        XCTAssertTrue(raw[0]["colorBreak"] is NSNull)
    }

    func testResizingMovesTheOutlineWithTheBoxAndPuttingBackRestoresIt() throws {
        let draft = try draft()
        draft.resize(caseID: "front", proposalID: "a", to: [100, 100, 300, 300])
        let resized = try XCTUnwrap(draft.box(caseID: "front", proposalID: "a"))
        XCTAssertEqual(resized.bbox, [100, 100, 300, 300])
        let raw = try XCTUnwrap((draft.cases.first?["proposals"] as? [[String: Any]])?.first)
        let polygon = try XCTUnwrap(raw["polygon"] as? [[Double]])
        XCTAssertEqual(polygon[1], [300, 100], "the outline is scaled into the new box")
        XCTAssertEqual(draft.auditLog(caseID: "front").first?["event_type"] as? String, "bbox_resized")
        draft.putBoxBack(caseID: "front", proposalID: "a")
        XCTAssertEqual(draft.box(caseID: "front", proposalID: "a")?.bbox, [100, 100, 200, 200])
        XCTAssertEqual(draft.auditLog(caseID: "front").first?["event_type"] as? String, "bbox_reset")
    }

    func testAMissedDefectIsAManualBoxWithItsOwnEvent() throws {
        let draft = try draft()
        let id = try XCTUnwrap(draft.addBox(caseID: "front", bbox: [10, 20, 60, 90]))
        XCTAssertTrue(id.hasPrefix("manual-"))
        let added = try XCTUnwrap(draft.box(caseID: "front", proposalID: id))
        XCTAssertEqual(added.status, "accepted")
        XCTAssertEqual(added.family, "tear_chip")
        XCTAssertEqual(added.source, "manual")
        XCTAssertEqual(draft.auditLog(caseID: "front").first?["event_type"] as? String, "box_added")
        XCTAssertNil(draft.addBox(caseID: "front", bbox: [10, 20, 15, 25]), "a slip of the finger is not a box")
    }

    /// Fields the phone does not know (outlines, the import's own keys) go back to the server unchanged.
    func testEverythingThePhoneDoesNotChangeIsKept() throws {
        let draft = try draft()
        draft.keep(caseID: "front", proposalID: "b")
        let first = try XCTUnwrap(draft.cases.first)
        XCTAssertEqual((first["someFieldThePhoneDoesNotKnow"] as? [String: Any])?["kept"] as? Bool, true)
        let a = try XCTUnwrap((first["proposals"] as? [[String: Any]])?.first)
        XCTAssertNotNil(a["polygon"])
        XCTAssertEqual(a["originalStatus"] as? String, "needs_review")
    }

    func testKeptListAndWaitingBoxes() throws {
        let draft = try draft()
        let queue = draft.buildQueue()
        XCTAssertEqual(draft.waiting(queue: queue).count, 4)
        draft.keep(caseID: "front", proposalID: "a")
        draft.setSeverity(caseID: "front", proposalID: "a", band: 3)
        XCTAssertEqual(draft.waiting(queue: queue).count, 3)
        XCTAssertEqual(draft.kept().map(\.box.id), ["a"])
    }
}

final class AINoteTests: XCTestCase {
    func testTheNoteIsReadAsWhatItSawTheVerdictAndWhatFoundIt() {
        let note = """
        Small crease near the top right corner of the cover.
        VLM verdict: confirm
        VLM evidence: crease visible
        VLM box: 10,10,20,20
        Consensus: rfdetr, vlm
        """
        let summary = AINote.summarize(note)
        XCTAssertEqual(summary.saw, "Small crease near the top right corner of the cover.")
        XCTAssertEqual(summary.verdict, "The checker agreed this is damage.")
        XCTAssertEqual(summary.foundBy, "the damage finder and the AI checker")
    }

    func testTheDescribersTagAndUnderscoresAreCleanedAway() {
        let summary = AINote.summarize("water_damage along the spine (water_damage, damage=yes)")
        XCTAssertEqual(summary.saw, "water damage along the spine.")
    }

    func testAnEmptyNoteSaysNothing() {
        XCTAssertNil(AINote.summarize("VLM judge attempted; no narrative note returned.").saw)
        XCTAssertNil(AINote.summarize("").saw)
    }
}

final class AuditAPITests: XCTestCase {
    private let reviewJSON: [String: Any] = [
        "submission_id": "sub-1", "job_id": "job-1", "version": 3, "state": "in_review",
        "cases": [auditCase("front", view: "front_flat", [box("a")])], "selected_case_id": "front", "review_everything": false,
        "active_seconds": 120, "guide": guideJSON, "cover_outlines": ["front": [[0, 0], [1000, 0], [1000, 1000], [0, 1000]]],
    ]

    func testOpensTheReviewWithItsGuideAndOutlines() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/capture-submissions/sub-1/review", json: reviewJSON)
        let review = try await CaptureAPI(base: apiBase, http: http, bearer: { "tok" }).review("sub-1")
        XCTAssertEqual(review.version, 3)
        XCTAssertEqual(review.jobID, "job-1")
        XCTAssertEqual(review.guide?.kinds["spine_issue"]?.countBands, [2, 5, 10, 20])
        XCTAssertEqual(review.cases.count, 1)
        XCTAssertEqual(review.activeSeconds, 120)
        XCTAssertNotNil(review.coverOutlines["front"])
    }

    func testSavingSendsTheWholeReviewAsTheGuidedEditor() async throws {
        let http = FakeHTTP()
        var saved = reviewJSON
        saved["version"] = 4
        http.answer("PUT", "/capture-submissions/sub-1/review", json: saved)
        let api = CaptureAPI(base: apiBase, http: http, bearer: { "tok" })
        let mutation = UUID()
        let answer = try await api.saveReview("sub-1", ReviewSave(version: 3, jobID: "job-1", mutationID: mutation,
            cases: [auditCase("front", view: "front_flat", [box("a")])], selectedCaseID: "front", completed: true,
            activeSeconds: 130, reviewEverything: true))
        XCTAssertEqual(answer.version, 4)
        let body = try XCTUnwrap(http.last("/capture-submissions/sub-1/review")?.body)
        XCTAssertEqual(body["version"] as? Int, 3)
        XCTAssertEqual(body["job_id"] as? String, "job-1")
        XCTAssertEqual(body["mutation_id"] as? String, mutation.uuidString.lowercased())
        XCTAssertEqual(body["state"] as? String, "completed")
        XCTAssertEqual(body["editor"] as? String, "guided")
        XCTAssertEqual(body["active_seconds"] as? Int, 130)
        XCTAssertEqual(body["review_everything"] as? Bool, true)
        XCTAssertEqual((body["cases"] as? [[String: Any]])?.first?["id"] as? String, "front")
    }

    func testAReviewChangedElsewhereIsAConflict() async {
        let http = FakeHTTP()
        http.answer("PUT", "/capture-submissions/sub-1/review", status: 409,
                    json: ["detail": "Review changed in another browser; reload the saved version before continuing"])
        do {
            _ = try await CaptureAPI(base: apiBase, http: http, bearer: { "tok" }).saveReview("sub-1",
                ReviewSave(version: 3, jobID: "job-1", mutationID: UUID(), cases: [], selectedCaseID: nil, completed: false, activeSeconds: nil))
            XCTFail("expected a refusal")
        } catch let refusal as APIRefusal {
            XCTAssertEqual(refusal.status, 409)
        } catch { XCTFail("\(error)") }
    }

    func testAPhotoIsReadFromItsArchivedAsset() async throws {
        let http = FakeHTTP()
        http.answer("GET", "/capture-submissions/sub-1/assets/asset-9", json: ["not": "an image, but bytes all the same"])
        let data = try await CaptureAPI(base: apiBase, http: http, bearer: { "tok" }).photo("capture_asset:sub-1:asset-9")
        XCTAssertFalse(data.isEmpty)
        XCTAssertEqual(http.last("/capture-submissions/sub-1/assets/asset-9")?.headers["Authorization"], "Bearer tok")
        do { _ = try await CaptureAPI(base: apiBase, http: http, bearer: { "tok" }).photo("https://elsewhere.invalid/x.jpg"); XCTFail() }
        catch {}
    }
}

final class SameSideMatchTests: XCTestCase {
    func testOnlyKeptMatchingFamilyOnSameSideAndAChangedTargetNeedsAnAnswer() throws {
        let kept = ["severityBand": 2]
        let draft = AuditDraft(cases: [
            auditCase("flat", view: "front_flat", [box("f", status: "accepted", extra: kept),
                box("wrong", family: "tear_chip", status: "accepted", extra: kept)]),
            auditCase("back", view: "back_flat", [box("other", status: "accepted", extra: kept)]),
            auditCase("angle", view: "front_angled", [box("a", status: "accepted", extra: kept)])
        ], guide: try guide())
        XCTAssertEqual(draft.flatChoices(caseID: "angle", proposalID: "a").map { $0.id }, ["f"])
        draft.setViewMatch(caseID: "angle", proposalID: "a", choice: "same:f")
        XCTAssertEqual(draft.box(caseID: "angle", proposalID: "a")?.viewMatch, "same:f")
        XCTAssertEqual(draft.auditLog(caseID: "angle").first?["event_type"] as? String, "view_match_changed")
        draft.turnDown(caseID: "flat", proposalID: "f", reason: "artwork")
        XCTAssertFalse(draft.isSettled(caseID: "angle", proposalID: "a"))
        draft.setViewMatch(caseID: "angle", proposalID: "a", choice: "distinct")
        XCTAssertTrue(draft.isSettled(caseID: "angle", proposalID: "a"))
    }
}

final class GradeExplanationTests: XCTestCase {
    func testResultExplainsALinkAndAnEditAndRemainsCompatibleWithOldBooks() throws {
        var payload: [String: Any] = ["state": "ready", "submission_id": "s", "grade": "7.5"]
        func read() throws -> CaptureResult {
            try JSONDecoder().decode(CaptureResult.self, from: JSONSerialization.data(withJSONObject: payload))
        }
        XCTAssertNil(try read().reviewSummary)
        payload["review_summary"] = ["compared_to": "prior_review", "page": "tan", "observed_boxes": 2,
                                     "linked_pairs": 1, "counted_boxes": 1, "changes": ["Count 2 → 20"]]
        payload["defects"] = [["id": "a", "view": "front_angled", "status": "added", "label": "Corner",
                               "grade_note": "Counted once", "counted": false]]
        let result = try read()
        XCTAssertEqual(result.reviewSummary?.changes, ["Count 2 → 20"])
        XCTAssertEqual(result.reviewSummary?.countedBoxes, 1)
        XCTAssertEqual(result.defects.first?.gradeNote, "Counted once")
    }
}
