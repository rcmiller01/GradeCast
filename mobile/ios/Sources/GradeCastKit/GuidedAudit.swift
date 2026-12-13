import Foundation

/// What the audit shows beside each choice (served with the review as `guide`; `app/config/audit_guide_v2.json`).
public struct AuditGuide: Decodable, Sendable, Equatable {
    public struct State: Decodable, Sendable, Equatable { public let id: String; public let label: String }
    public struct Kind: Decodable, Sendable, Equatable {
        public let label: String
        public let descriptions: [String]?
        public let states: [State]?
        public let asksColourBreak: Bool
        /// A counted kind: the highest count of each band but the last. The band comes from the count.
        public let countBands: [Int]?
        public let guidance: String?
        public let bandState: String?
        enum CodingKeys: String, CodingKey {
            case label, descriptions, states, guidance, bandState = "band_state"
            case asksColourBreak = "asks_colour_break", countBands = "count_bands"
        }
        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            label = try c.decode(String.self, forKey: .label)
            descriptions = try c.decodeIfPresent([String].self, forKey: .descriptions)
            states = try c.decodeIfPresent([State].self, forKey: .states)
            guidance = try c.decodeIfPresent(String.self, forKey: .guidance)
            bandState = try c.decodeIfPresent(String.self, forKey: .bandState)
            asksColourBreak = try c.decodeIfPresent(Bool.self, forKey: .asksColourBreak) ?? false
            countBands = try c.decodeIfPresent([Int].self, forKey: .countBands)
        }
    }
    public let version: String
    public let bands: [String]
    public let checkByEye: [String]
    public let offered: [String]
    public let kinds: [String: Kind]
    enum CodingKeys: String, CodingKey { case version, bands, checkByEye = "check_by_eye", offered, kinds }
}

/// Words and small rules shared by the screens, as the web's `utils/guidedAudit.ts`.
public enum AuditWords {
    /// The review's coordinates: every photo is 1000 by 1000 canvas units.
    public static let canvas: Double = 1000
    public static let smallestDrawnBox: Double = 12
    public static let newBoxFamily = "tear_chip"
    public static let bandNames = ["Trace", "Minor", "Moderate", "Major", "Severe"]
    public static let byEye = ["stains", "foxing", "surface wear", "fading", "water damage"]
    public static let reasons: [(id: String, label: String)] = [
        ("artwork", "It is part of the artwork"),
        ("photo_artifact", "Glare, shadow or something in the photo"),
        ("nothing_there", "Nothing is there"),
        ("rejected_duplicate", "It is the same damage as another box"),
        ("other", "Something else"),
    ]
    public static let viewOrder = ["front_flat", "back_flat", "front_angled", "back_angled", "centerfold"]

    public static func viewLabel(_ view: String) -> String {
        switch view {
        case "front_flat": return "Front cover"
        case "back_flat": return "Back cover"
        case "front_angled": return "Front cover, angled"
        case "back_angled": return "Back cover, angled"
        case "centerfold": return "Centerfold"
        default: return view.replacingOccurrences(of: "_", with: " ")
        }
    }

    public static func kindLabel(_ family: String, guide: AuditGuide?) -> String {
        guide?.kinds[family]?.label ?? family.replacingOccurrences(of: "_", with: " ")
    }

    public static func whereOnCover(_ bbox: [Double]) -> String {
        guard bbox.count == 4 else { return "" }
        let x = (bbox[0] + bbox[2]) / 2 / canvas, y = (bbox[1] + bbox[3]) / 2 / canvas
        let vertical = y < 1.0 / 3 ? "Top" : y > 2.0 / 3 ? "Bottom" : "Middle"
        let horizontal = x < 1.0 / 3 ? "left" : x > 2.0 / 3 ? "right" : "center"
        return vertical == "Middle" && horizontal == "center" ? "Center" : "\(vertical) \(horizontal)"
    }

    /// The band a counted kind's count gives (Robert, 13 Nov: spine ticks, 1-2 Trace ... over 20 Severe).
    public static func bandFromCount(_ count: Int, bounds: [Int]) -> Int {
        (bounds.firstIndex { count <= $0 } ?? bounds.count) + 1
    }
}

public enum ColorBreak: Equatable, Sendable { case unanswered, yes, no, notSure }

/// One box of the review, read from its JSON. The JSON itself stays in the draft, untouched where not changed.
public struct AuditBox: Equatable, Sendable, Identifiable {
    public let id: String
    public let family: String
    public let status: String
    public let originalStatus: String?
    public let source: String?
    public let bbox: [Double]
    public let originalBbox: [Double]
    public let severityBand: Int?
    public let rejectionReason: String?
    public let reviewerNote: String
    public let duplicateResolution: String?
    public let canonicalCaseID: String?
    public let canonicalProposalID: String?
    public let attachmentState: String?
    public let viewMatch: String
    public let defectCount: Int?
    public let colorBreak: ColorBreak
    public let vlmNotes: String
    public let autoResolved: Bool
    public let qaSample: Bool
    public let humanVerified: Bool

    init(_ json: [String: Any]) {
        id = json["id"] as? String ?? ""
        family = json["family"] as? String ?? ""
        status = json["status"] as? String ?? "pending"
        originalStatus = json["originalStatus"] as? String
        source = json["source"] as? String
        bbox = Self.numbers(json["bbox"])
        originalBbox = Self.numbers(json["originalBbox"] ?? json["bbox"])
        severityBand = (json["severityBand"] as? NSNumber)?.intValue
        rejectionReason = json["rejectionReason"] as? String
        reviewerNote = json["reviewerNote"] as? String ?? ""
        duplicateResolution = json["duplicateResolution"] as? String
        canonicalCaseID = json["canonicalDuplicateAuditSessionId"] as? String
        canonicalProposalID = json["canonicalDuplicateProposalId"] as? String
        attachmentState = json["attachmentState"] as? String
        let choice = json["viewMatch"] as? [String: Any]
        if choice?["mode"] as? String == "same", let target = choice?["flatId"] as? String {
            viewMatch = "same:" + target
        } else { viewMatch = choice?["mode"] as? String == "distinct" ? "distinct" : "auto" }
        defectCount = (json["defectCount"] as? NSNumber)?.intValue
        switch json["colorBreak"] {
        case nil: colorBreak = .unanswered
        case is NSNull: colorBreak = .notSure
        case let value as Bool: colorBreak = value ? .yes : .no
        default: colorBreak = .unanswered
        }
        vlmNotes = json["vlmNotes"] as? String ?? ""
        let evidence = ((json["vlm"] as? [String: Any])?["evidence"] as? [String: Any]) ?? [:]
        autoResolved = evidence["audit_auto_resolved"] as? Bool == true
        qaSample = evidence["qa_sample"] as? Bool == true
        humanVerified = evidence["human_verified"] as? Bool == true
    }

    static func numbers(_ value: Any?) -> [Double] { (value as? [Any] ?? []).compactMap { ($0 as? NSNumber)?.doubleValue } }

    /// A box the tester has to look at: everything the first pass did not settle, and its spot checks.
    public var needsTester: Bool {
        !autoResolved || qaSample || (status == "accepted" && ["detached_cover", "missing_piece", "spine_split", "spine_issue"].contains(family))
    }
}

public struct AuditQueueEntry: Equatable, Sendable, Hashable {
    public let caseID: String
    public let proposalID: String
    /// The first pass was unsure of it. Fixed when the queue is built.
    public let doubtful: Bool
    public init(caseID: String, proposalID: String, doubtful: Bool) {
        self.caseID = caseID; self.proposalID = proposalID; self.doubtful = doubtful
    }
}

public struct KeptBox: Sendable, Equatable {
    public let caseID: String
    public let view: String
    public let box: AuditBox
    public let automatic: Bool
}

/// The review being audited, as the web's guided audit works on it: one box at a time, every decision with the
/// audit-log event the server counts as a human answer (`capture_audit_queue.validate_cases`). Not thread-safe:
/// one owner, the screen.
public final class AuditDraft {
    public private(set) var cases: [[String: Any]]
    public let guide: AuditGuide?
    private let now: () -> Date

    public let reviewEverything: Bool

    public init(cases: [[String: Any]], guide: AuditGuide?, reviewEverything: Bool = false,
                now: @escaping () -> Date = Date.init) {
        self.reviewEverything = reviewEverything
        self.cases = cases
        self.guide = guide
        self.now = now
    }

    // MARK: reading

    public static let pageOptions = ["unknown", "white", "off_white_to_white", "off_white", "cream_to_off_white",
                                     "cream", "light_tan_to_off_white", "light_tan", "tan", "brown", "slightly_brittle", "brittle"]

    public static func pageLabel(_ value: String) -> String {
        value.replacingOccurrences(of: "off_white", with: "off-white").replacingOccurrences(of: "_", with: " ").capitalized
    }

    public var pageCondition: String {
        let known = Set(cases.compactMap { $0["pageColor"] as? String }).subtracting(["unknown"])
        return known.count > 1 ? "" : known.first ?? "unknown"
    }

    public func setPageCondition(_ choice: String) {
        guard Self.pageOptions.contains(choice) else { return }
        for i in cases.indices {
            var json = cases[i]
            let previous = json["pageColor"] as? String ?? "unknown"
            guard previous != choice else { continue }
            json["pageColor"] = choice
            json["updatedAt"] = Self.timestamp(now())
            let event = makeEvent(caseJSON: json, proposal: [:], type: "page_color_changed",
                                  before: ["page_color": previous], after: ["page_color": choice],
                                  details: Self.pageLabel(choice), reason: nil)
            json["auditLog"] = [event] + ((json["auditLog"] as? [[String: Any]]) ?? [])
            cases[i] = json
        }
    }

    public func countBands(_ family: String) -> [Int]? {
        guide?.kinds[family]?.countBands ?? (family == "spine_issue" ? [2, 5, 10, 20] : nil)
    }

    public var caseIDs: [String] { cases.compactMap { $0["id"] as? String } }
    public func view(caseID: String) -> String { caseJSON(caseID)?["view"] as? String ?? "" }
    public func imageURI(caseID: String) -> String? {
        let json = caseJSON(caseID)
        return (json?["submittedCoverImageUri"] as? String) ?? (json?["imageUrl"] as? String)
    }
    public func boxes(caseID: String) -> [AuditBox] { proposals(caseID).map(AuditBox.init) }
    public func box(caseID: String, proposalID: String) -> AuditBox? { boxes(caseID: caseID).first { $0.id == proposalID } }
    public func auditLog(caseID: String) -> [[String: Any]] { caseJSON(caseID)?["auditLog"] as? [[String: Any]] ?? [] }

    /// The order the boxes are asked in: doubtful ones first, then by photo, then top to bottom. It never reshuffles.
    public func buildQueue() -> [AuditQueueEntry] {
        let statusOrder = ["needs_review": 0, "pending": 1, "accepted": 2, "rejected": 3]
        var items: [(view: String, box: AuditBox, caseID: String, n: Int)] = []
        for json in cases {
            guard let caseID = json["id"] as? String else { continue }
            let view = json["view"] as? String ?? ""
            for box in proposals(caseID).map(AuditBox.init) where reviewEverything || box.needsTester {
                items.append((view, box, caseID, items.count))
            }
        }
        items.sort { a, b in
            let sa = statusOrder[a.box.status] ?? 4, sb = statusOrder[b.box.status] ?? 4
            if sa != sb { return sa < sb }
            let va = AuditWords.viewOrder.firstIndex(of: a.view) ?? 9, vb = AuditWords.viewOrder.firstIndex(of: b.view) ?? 9
            if va != vb { return va < vb }
            let ya = a.box.bbox.count == 4 ? a.box.bbox[1] : 0, yb = b.box.bbox.count == 4 ? b.box.bbox[1] : 0
            if ya != yb { return ya < yb }
            let xa = a.box.bbox.first ?? 0, xb = b.box.bbox.first ?? 0
            if xa != xb { return xa < xb }
            return a.n < b.n
        }
        return items.map { AuditQueueEntry(caseID: $0.caseID, proposalID: $0.box.id,
            doubtful: $0.box.source != "manual" && ($0.box.status == "needs_review" || $0.box.originalStatus == "needs_review")) }
    }

    /// Boxes the first pass settled that nobody had to look at.
    public var automaticCount: Int { reviewEverything ? 0 : cases.reduce(0) { $0 + (($1["proposals"] as? [[String: Any]]) ?? []).map(AuditBox.init).filter { !$0.needsTester }.count } }

    /// The boxes this one can be called a duplicate of: the ones kept in the same photo.
    public func duplicateTargets(caseID: String, proposalID: String) -> [AuditBox] {
        boxes(caseID: caseID).filter { $0.id != proposalID && $0.status == "accepted" }
    }

    /// Nothing more to ask about this box. The server asks the same of a completed audit.
    public func isSettled(caseID: String, proposalID: String) -> Bool {
        guard let box = box(caseID: caseID, proposalID: proposalID) else { return false }
        if !box.humanVerified {
            if box.autoResolved && (reviewEverything || box.needsTester) { return false }
            if !box.autoResolved && auditLog(caseID: caseID).contains(where: {
                $0["proposal_id"] as? String == proposalID &&
                    ["audit_first_pass_projection", "audit_first_pass_auto_resolve"].contains($0["reason"] as? String ?? "")
            }) { return false }
        }
        if box.status == "rejected" {
            if box.rejectionReason == "rejected_duplicate" {
                return box.duplicateResolution == "linked" && box.canonicalCaseID == caseID
                    && duplicateTargets(caseID: caseID, proposalID: proposalID).contains { $0.id == box.canonicalProposalID }
            }
            guard let reason = box.rejectionReason, !reason.isEmpty else { return false }
            return reason != "other" || !box.reviewerNote.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
        guard box.status == "accepted" else { return false }
        if box.viewMatch.hasPrefix("same:") && !flatChoices(caseID: caseID, proposalID: proposalID)
            .contains(where: { "same:" + $0.id == box.viewMatch }) { return false }
        let kind = guide?.kinds[box.family]
        let fixed = kind?.states?.contains(where: { $0.id == box.attachmentState }) == true
        if box.family == "detached_cover" { return fixed }
        guard let band = box.severityBand, (1...5).contains(band) else { return false }
        if let bounds = countBands(box.family) {
            guard let count = box.defectCount, (1...50).contains(count) else { return false }
            return box.attachmentState == nil && band == AuditWords.bandFromCount(count, bounds: bounds)
        }
        if let marker = kind?.bandState {
            return box.attachmentState == marker || (fixed && band == 5)
        }
        return box.attachmentState == nil
    }

    /// Queue entries still waiting for an answer, with their place in the queue.
    public func waiting(queue: [AuditQueueEntry]) -> [(at: Int, entry: AuditQueueEntry)] {
        queue.enumerated().filter { !isSettled(caseID: $0.element.caseID, proposalID: $0.element.proposalID) }
            .map { ($0.offset, $0.element) }
    }

    /// Keep the queue intact for Back. An earlier duplicate may have lost its target.
    public func nextWaiting(queue: [AuditQueueEntry], after index: Int = -1) -> Int? {
        let open = waiting(queue: queue)
        return open.first(where: { $0.at > index })?.at ?? open.first?.at
    }

    /// Every kept box, the way the grade will read it. "Automatic": kept by the first pass, never opened.
    public func kept(queue: [AuditQueueEntry] = []) -> [KeptBox] {
        cases.flatMap { json -> [KeptBox] in
            guard let caseID = json["id"] as? String else { return [] }
            let view = json["view"] as? String ?? ""
            return proposals(caseID).map(AuditBox.init).filter { $0.status == "accepted" && $0.family != "custom" }.map { box in
                KeptBox(caseID: caseID, view: view, box: box,
                        automatic: !box.needsTester && !queue.contains { $0.caseID == caseID && $0.proposalID == box.id })
            }
        }
    }

    // MARK: answers (each as the web's GuidedAudit.tsx)

    public func keep(caseID: String, proposalID: String) {
        guard let box = box(caseID: caseID, proposalID: proposalID), box.status != "accepted" || !box.humanVerified else { return }
        change(caseID, proposalID, event: "proposal_accepted", details: "Kept in the guided audit") { p in
            p["status"] = "accepted"; p.removeValue(forKey: "rejectionReason"); Self.forgetDuplicate(&p)
        }
    }

    public func turnDown(caseID: String, proposalID: String, reason: String) {
        change(caseID, proposalID, event: "proposal_rejected", details: reason) { p in
            p["viewMatch"] = NSNull()
            p["status"] = "rejected"; p["rejectionReason"] = reason; Self.forgetDuplicate(&p)
            // The server takes a duplicate link with that reason only, and wants one of its two states with it.
            if reason == "rejected_duplicate" { p["duplicateResolution"] = "needs_canonical" }
        }
    }

    public func sameAs(caseID: String, proposalID: String, otherID: String) {
        change(caseID, proposalID, event: "proposal_rejected", details: "rejected_duplicate of \(otherID)") { p in
            p["duplicateResolution"] = "linked"; p["canonicalDuplicateAuditSessionId"] = caseID; p["canonicalDuplicateProposalId"] = otherID
        }
    }

    public func flatCaseID(for caseID: String) -> String? {
        let side = view(caseID: caseID)
        guard side == "front_angled" || side == "back_angled" else { return nil }
        let flat = side == "front_angled" ? "front_flat" : "back_flat"
        return caseIDs.first { view(caseID: $0) == flat }
    }

    public func flatChoices(caseID: String, proposalID: String) -> [AuditBox] {
        guard let flat = flatCaseID(for: caseID), let angle = box(caseID: caseID, proposalID: proposalID) else { return [] }
        let taken = Set(boxes(caseID: caseID).filter { $0.id != proposalID && $0.status == "accepted" }.map(\.viewMatch))
        return boxes(caseID: flat).filter { $0.status == "accepted" && $0.family == angle.family && !taken.contains("same:" + $0.id) }
    }

    public func setViewMatch(caseID: String, proposalID: String, choice: String) {
        guard flatCaseID(for: caseID) != nil,
              choice == "auto" || choice == "distinct" || flatChoices(caseID: caseID, proposalID: proposalID)
                .contains(where: { "same:" + $0.id == choice }) else { return }
        change(caseID, proposalID, event: "view_match_changed", details: choice) { p in
            if choice == "auto" { p["viewMatch"] = NSNull() }
            else if choice == "distinct" { p["viewMatch"] = ["mode": "distinct"] }
            else { p["viewMatch"] = ["mode": "same", "flatId": String(choice.dropFirst(5))] }
        }
    }

    public func setFamily(caseID: String, proposalID: String, family: String) {
        guard box(caseID: caseID, proposalID: proposalID)?.family != family else { return }
        change(caseID, proposalID, event: "family_changed", details: family) { p in
            p["family"] = family
            p["viewMatch"] = NSNull()
            for key in ["severityBand", "attachmentState", "defectCount", "colorBreak"] { p.removeValue(forKey: key) }
        }
    }

    public func setSeverity(caseID: String, proposalID: String, band: Int) {
        guard let box = box(caseID: caseID, proposalID: proposalID), box.family != "detached_cover",
              (1...5).contains(band) else { return }
        let marker = guide?.kinds[box.family]?.bandState
        guard box.severityBand != band || box.attachmentState != marker else { return }
        let name = (guide?.bands ?? AuditWords.bandNames).indices.contains(band - 1) ? (guide?.bands ?? AuditWords.bandNames)[band - 1] : "\(band)"
        change(caseID, proposalID, event: "severity_changed", details: name) { p in
            p["severityBand"] = band
            p["attachmentState"] = marker
        }
    }

    public func setAttachment(caseID: String, proposalID: String, state: String) {
        guard let box = box(caseID: caseID, proposalID: proposalID),
              let choice = guide?.kinds[box.family]?.states?.first(where: { $0.id == state }) else { return }
        change(caseID, proposalID, event: "severity_changed", details: choice.label) { p in
            p["attachmentState"] = choice.id
            p.removeValue(forKey: "defectCount")
            if box.family == "detached_cover" { p.removeValue(forKey: "severityBand") }
            else { p["severityBand"] = 5 }
        }
    }

    public func setColorBreak(caseID: String, proposalID: String, value: ColorBreak) {
        change(caseID, proposalID, event: "severity_changed", details: "Colour break · \(value)") { p in
            switch value {
            case .yes: p["colorBreak"] = true
            case .no: p["colorBreak"] = false
            case .notSure: p["colorBreak"] = NSNull()
            case .unanswered: p.removeValue(forKey: "colorBreak")
            }
        }
    }

    public func setCount(caseID: String, proposalID: String, count: Int) {
        let value = min(50, max(1, count))
        change(caseID, proposalID, event: "severity_changed", details: "Count · \(value)") { $0["defectCount"] = value }
    }

    public func setNote(caseID: String, proposalID: String, note: String) {
        change(caseID, proposalID) { $0["reviewerNote"] = String(note.prefix(200)) }
    }

    public func resize(caseID: String, proposalID: String, to next: [Double]) {
        guard next.count == 4, let box = box(caseID: caseID, proposalID: proposalID), box.bbox.count == 4 else { return }
        let moved = box.bbox[2] - box.bbox[0] == next[2] - next[0] && box.bbox[3] - box.bbox[1] == next[3] - next[1]
        change(caseID, proposalID, event: moved ? "bbox_moved" : "bbox_resized",
               details: next.map { String(Int($0)) }.joined(separator: ",")) { p in
            if let polygon = p["polygon"] as? [[Any]] { p["polygon"] = Self.fit(polygon, from: box.bbox, to: next) }
            p["bbox"] = next
        }
    }

    public func putBoxBack(caseID: String, proposalID: String) {
        guard let box = box(caseID: caseID, proposalID: proposalID) else { return }
        change(caseID, proposalID, event: "bbox_reset", details: box.originalBbox.map { String(Int($0)) }.joined(separator: ",")) { p in
            p["bbox"] = p["originalBbox"] ?? p["bbox"]
            if let original = p["originalPolygon"] { p["polygon"] = original } else if p["polygon"] != nil { p["polygon"] = NSNull() }
        }
    }

    /// A missed defect drawn by the tester. Returns its id, or nil for a box too small to be meant.
    @discardableResult
    public func addBox(caseID: String, bbox: [Double]) -> String? {
        guard bbox.count == 4, bbox[2] - bbox[0] >= AuditWords.smallestDrawnBox, bbox[3] - bbox[1] >= AuditWords.smallestDrawnBox,
              let index = cases.firstIndex(where: { $0["id"] as? String == caseID }) else { return nil }
        let created = Self.timestamp(now())
        let id = "manual-\(UUID().uuidString.lowercased())"
        let family = AuditWords.newBoxFamily
        let drawn: [String: Any] = [
            "id": id, "family": family, "originalFamily": family, "bbox": bbox, "originalBbox": bbox,
            "status": "accepted", "originalStatus": "needs_review", "source": "manual", "pressability": "unknown", "colorBreak": NSNull(),
            "vlm": ["mode": "combined", "model": "human_added", "confidence": 1, "parsed": true, "evidence": ["human_verified": true]],
            "vlmNotes": "", "originalVlmNotes": "", "vlmReviewReasons": [String](), "originalVlmReviewReasons": [String](),
            "reviewerNote": "Human-added box.", "updatedAt": created,
        ]
        var json = cases[index]
        let event = makeEvent(caseJSON: json, proposal: drawn, type: "box_added", before: ["proposal_exists": false],
                              after: Self.snapshot(drawn), details: bbox.map { String(Int($0)) }.joined(separator: ","), reason: "Human-added box")
        json["proposals"] = ((json["proposals"] as? [[String: Any]]) ?? []) + [drawn]
        json["auditLog"] = [event] + ((json["auditLog"] as? [[String: Any]]) ?? [])
        json["updatedAt"] = created
        cases[index] = json
        return id
    }

    // MARK: inside

    private func caseJSON(_ caseID: String) -> [String: Any]? { cases.first { $0["id"] as? String == caseID } }
    private func proposals(_ caseID: String) -> [[String: Any]] { caseJSON(caseID)?["proposals"] as? [[String: Any]] ?? [] }

    private static func forgetDuplicate(_ p: inout [String: Any]) {
        p.removeValue(forKey: "duplicateResolution")
        p.removeValue(forKey: "canonicalDuplicateAuditSessionId")
        p.removeValue(forKey: "canonicalDuplicateProposalId")
    }

    /// Changes one box; a decision also gets its audit-log event and marks the box human-verified, as the web does.
    private func change(_ caseID: String, _ proposalID: String, event type: String? = nil, details: String = "",
                        _ update: (inout [String: Any]) -> Void) {
        guard let c = cases.firstIndex(where: { $0["id"] as? String == caseID }) else { return }
        var json = cases[c]
        var list = json["proposals"] as? [[String: Any]] ?? []
        guard let p = list.firstIndex(where: { $0["id"] as? String == proposalID }) else { return }
        let before = list[p]
        var after = before
        update(&after)
        // A kept box of a counted kind carries the band its count gives.
        if let family = after["family"] as? String, let bounds = countBands(family), after["status"] as? String == "accepted" {
            if let count = (after["defectCount"] as? NSNumber)?.intValue, (1...50).contains(count) {
                after["severityBand"] = AuditWords.bandFromCount(count, bounds: bounds)
            } else {
                after.removeValue(forKey: "severityBand")
            }
        }
        let updated = Self.timestamp(now())
        after["updatedAt"] = updated
        if let type {
            var vlm = after["vlm"] as? [String: Any] ?? [:]
            var evidence = vlm["evidence"] as? [String: Any] ?? [:]
            evidence["human_verified"] = true
            vlm["evidence"] = evidence
            after["vlm"] = vlm
            let event = makeEvent(caseJSON: json, proposal: after, type: type, before: Self.snapshot(before),
                                  after: Self.snapshot(after), details: details, reason: nil)
            json["auditLog"] = [event] + ((json["auditLog"] as? [[String: Any]]) ?? [])
        }
        list[p] = after
        json["proposals"] = list
        json["updatedAt"] = updated
        cases[c] = json
    }

    /// The web's `makeAuditEvent`.
    private func makeEvent(caseJSON json: [String: Any], proposal: [String: Any], type: String, before: [String: Any],
                           after: [String: Any], details: String, reason: String?) -> [String: Any] {
        let log = json["auditLog"] as? [[String: Any]] ?? []
        let greatest = log.compactMap { ($0["client_sequence"] as? NSNumber)?.intValue }.max() ?? 0
        var sources = json["sourceModels"] as? [String: Any] ?? [:]
        if let model = (proposal["vlm"] as? [String: Any])?["model"] { sources["vlm"] = model }
        if (sources["policy_version"] as? String ?? "").isEmpty { sources["policy_version"] = json["pipelineVersion"] ?? NSNull() }
        var event: [String: Any] = [
            "event_id": UUID().uuidString.lowercased(), "client_event_id": UUID().uuidString.lowercased(),
            "client_sequence": max(greatest, log.count) + 1, "audit_session_id": json["id"] ?? "",
            "collection_item_id": json["collectionItemId"] ?? NSNull(), "gcd_issue_id": json["gcdIssueId"] ?? NSNull(),
            "rl_group_id": json["rlGroupId"] ?? NSNull(), "rl_group_index": json["rlGroupIndex"] ?? NSNull(),
            "rl_group_size": json["rlGroupSize"] ?? NSNull(), "view": json["view"] ?? "", "proposal_id": proposal["id"] ?? NSNull(),
            "event_type": type, "created_at_client": Self.timestamp(now()), "created_at_server": NSNull(),
            "reviewer_id": json["reviewerId"] ?? "ios-reviewer", "online_state": "online", "source_models": sources,
            "before": before, "after": after, "page_color": json["pageColor"] ?? "unknown",
            "display": ["action": type.split(separator: "_").map { $0.prefix(1).uppercased() + $0.dropFirst() }.joined(separator: " "),
                        "details": details],
            "sync_status": "queued",
        ]
        if let reason { event["reason"] = reason }
        return event
    }

    /// The web's `proposalSnapshot`.
    static func snapshot(_ p: [String: Any]) -> [String: Any] {
        [
            "bbox": p["bbox"] ?? [Double](), "polygon": p["polygon"] ?? NSNull(), "family": p["family"] ?? "",
            "attachment_state": p["attachmentState"] ?? NSNull(), "view_match": p["viewMatch"] ?? NSNull(),
            "color_break": p["colorBreak"] ?? NSNull(), "defect_count": p["defectCount"] ?? NSNull(),
            "severity_band": p["severityBand"] ?? NSNull(), "status": p["status"] ?? "", "vlm_notes": p["vlmNotes"] ?? "",
            "vlm_review_reasons": p["vlmReviewReasons"] ?? [String](), "reviewer_note": p["reviewerNote"] ?? "",
            "rejection_reason": p["rejectionReason"] ?? NSNull(), "duplicate_resolution": p["duplicateResolution"] ?? NSNull(),
            "canonical_duplicate_audit_session_id": p["canonicalDuplicateAuditSessionId"] ?? NSNull(),
            "canonical_duplicate_proposal_id": p["canonicalDuplicateProposalId"] ?? NSNull(), "proposal_exists": true,
        ]
    }

    /// An outline moved and scaled from one box into another, as the web's `fitPolygon`.
    static func fit(_ polygon: [[Any]], from old: [Double], to new: [Double]) -> [[Double]] {
        let ow = max(old[2] - old[0], 1), oh = max(old[3] - old[1], 1)
        return polygon.map { point in
            let x = (point.first as? NSNumber)?.doubleValue ?? 0, y = (point.dropFirst().first as? NSNumber)?.doubleValue ?? 0
            return [new[0] + (x - old[0]) / ow * (new[2] - new[0]), new[1] + (y - old[1]) / oh * (new[3] - new[1])]
        }
    }

    static func timestamp(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.string(from: date)
    }
}

/// The AI's note on a box in plain words (the web's `utils/aiNoteSummary.ts`): what it saw, what the checker
/// said, what found it. Every word shown comes from the note; the note itself is never changed.
public enum AINote {
    public struct Summary: Equatable, Sendable { public var saw: String?; public var verdict: String?; public var foundBy: String? }

    private static let verdicts = [
        "confirm": "The checker agreed this is damage.",
        "reject": "The checker thought this was not damage.",
        "review_rebox_reclass": "The checker thinks the box or the kind of damage is off.",
        "abstain": "The checker could not tell.",
    ]
    private static let finders: [(String, String)] = [
        ("rfdetr", "the damage finder"), ("detector", "the damage finder"), ("yolo", "the older damage finder"), ("vlm", "the AI checker"),
    ]
    private static let longSentence = 240

    public static func summarize(_ note: String?) -> Summary {
        let text = (note ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text != "VLM judge attempted; no narrative note returned." else { return Summary() }
        var verdictCode: String?, evidence: String?, sources: [String] = []
        var free: [(line: String, beforeVerdict: Bool)] = []
        for raw in text.components(separatedBy: "\n") {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.isEmpty { continue }
            if line.hasPrefix("VLM verdict:") { verdictCode = String(line.dropFirst("VLM verdict:".count)).trimmingCharacters(in: .whitespaces) }
            else if line.hasPrefix("VLM evidence:") { evidence = String(line.dropFirst("VLM evidence:".count)).trimmingCharacters(in: .whitespaces) }
            else if line.hasPrefix("VLM box:") { continue }
            else if line.hasPrefix("Consensus:") {
                sources = line.dropFirst("Consensus:".count).split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
            } else { free.append((line, verdictCode == nil)) }
        }
        let tagged = "damage=(?:yes|no|unsure)\\)"
        let own = free.first { $0.beforeVerdict && !matches($0.line, tagged) }?.line ?? evidence
        let describer = free.first { matches($0.line, tagged) }?.line
        let ownPlain = own.map(plain) ?? ""
        let describerPlain = describer.map(plain) ?? ""
        var saw = ownPlain.isEmpty ? describerPlain : ownPlain
        if !describerPlain.isEmpty && matches(ownPlain, "(?i)context-first|zoom pass|cloud critic") { saw = describerPlain }
        if saw.isEmpty, let first = free.first { saw = plain(first.line) }
        if saw.isEmpty && matches(text, "(?i)judge produced no verdict|api[ _]error") { saw = "The checker gave no answer: its request failed." }
        if saw.isEmpty && matches(text, "(?i)duplicate compactor merged this") { saw = "Merged into another box that shows the same damage." }

        var names: [String] = []
        for source in sources {
            let name = finders.first { $0.0 == source.lowercased() }?.1 ?? source
            if !names.contains(name) { names.append(name) }
        }
        names.sort { order($0) < order($1) }
        var summary = Summary()
        if !saw.isEmpty { summary.saw = saw }
        if let verdictCode, let words = verdicts[verdictCode] { summary.verdict = words }
        if !names.isEmpty {
            summary.foundBy = names.count < 2 ? names[0] : names.dropLast().joined(separator: ", ") + " and " + names.last!
        }
        return summary
    }

    private static func order(_ name: String) -> Int { finders.firstIndex { $0.1 == name } ?? finders.count }

    private static func matches(_ text: String, _ pattern: String) -> Bool { text.range(of: pattern, options: .regularExpression) != nil }

    private static func replace(_ text: String, _ pattern: String, _ with: String) -> String {
        text.replacingOccurrences(of: pattern, with: with, options: .regularExpression)
    }

    private static func plain(_ text: String) -> String {
        if matches(text, "(?i)judge produced no verdict|api[ _]error") || matches(text, "(?i)duplicate compactor merged this") { return "" }
        var cleaned = text
        if let range = cleaned.range(of: "(?<=[.!?]);\\s+", options: .regularExpression) { cleaned = String(cleaned[..<range.lowerBound]) }
        if let range = cleaned.range(of: "; review=") { cleaned = String(cleaned[..<range.lowerBound]) }
        cleaned = replace(cleaned, "\\s*\\[Jev read:[^\\]]*\\]", "")
        cleaned = replace(cleaned, "\\s*Color-fading proposals require human QA[^\\n]*", "")
        cleaned = replace(cleaned, "Cloud critic saw possible physical damage; routed to review instead of auto-confirming from a non-primary visual judge\\.\\s*", "")
        cleaned = replace(cleaned, "^VLM corrected class from \\S+ to \\S+\\.\\s*", "")
        cleaned = replace(cleaned, "^(?i:VLM (?:rejected|confirmed|accepted|verdict|note)):\\s*", "")
        cleaned = replace(cleaned, "(?i)\\s*\\(\\s*image \\d+[^)]*\\)", "")
        cleaned = replace(cleaned, "(?i)\\s+(?:in|on|from|of)\\s+(?:both\\s+)?(?:the\\s+)?(?:angled\\s+)?image \\d+(?:\\s+and\\s+image \\d+)?", "")
        cleaned = replace(cleaned, "\\s*\\([a-z_]+, damage=(?:yes|no|unsure)\\)", "")
        cleaned = replace(cleaned, "\\b([a-z]+)_([a-z]+)_([a-z]+)\\b", "$1 $2 $3")
        cleaned = replace(cleaned, "\\b([a-z]+)_([a-z]+)\\b", "$1 $2")
        cleaned = replace(cleaned, "\\s+", " ").trimmingCharacters(in: .whitespaces)
        guard !cleaned.isEmpty else { return "" }
        if !matches(cleaned, "[.!?]$") { cleaned += "." }
        return firstSentences(cleaned, limit: longSentence)
    }

    private static func firstSentences(_ text: String, limit: Int) -> String {
        guard text.count > limit else { return text }
        let sentences = text.replacingOccurrences(of: "(?<=[.!?])\\s+(?=[A-Z])", with: "\u{1}", options: .regularExpression)
            .components(separatedBy: "\u{1}")
        var kept = sentences[0].trimmingCharacters(in: .whitespaces)
        if Double(kept.count) > Double(limit) * 1.5 {
            return replace(String(kept.prefix(limit)), "\\s+\\S*$", "") + "…"
        }
        for next in sentences.dropFirst() {
            let candidate = kept + " " + next.trimmingCharacters(in: .whitespaces)
            if candidate.count > limit { break }
            kept = candidate
        }
        return kept
    }
}
