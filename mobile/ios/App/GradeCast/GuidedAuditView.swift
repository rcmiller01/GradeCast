import GradeCastKit
import SwiftUI

/// The guided audit on the iPhone (Robert, 15 Nov), as the web's `GuidedAudit.tsx`: one box at a time in plain
/// words, then each whole photo to look over, then everything that counts toward the grade before Finish.
struct GuidedAuditView: View {
    @EnvironmentObject private var app: AppModel
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.dismiss) private var dismiss
    @StateObject private var store: GuidedAuditStore
    let onFinished: () -> Void
    @State private var adding: String?          // "choose", or the case id to draw on
    @State private var looked = false

    init(app: AppModel, submissionID: String, onFinished: @escaping () -> Void) {
        _store = StateObject(wrappedValue: GuidedAuditStore(app: app, submissionID: submissionID))
        self.onFinished = onFinished
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                saveLine
                content
            }
            .padding(.horizontal, 20).padding(.vertical, 12)
            .frame(maxWidth: 1100, alignment: .leading)
            .readableColumn(1100)
        }
        .background(Slab.page.ignoresSafeArea())
        .navigationTitle("Your audit")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar(.hidden, for: .tabBar)
        .scrollDismissesKeyboard(.interactively)
        .toolbar { ToolbarItemGroup(placement: .keyboard) { Spacer(); Button("Done") { hideKeyboard() } } }
        .task { if store.phase == .loading { await store.open() } }
        .onChange(of: scenePhase) { _, phase in phase == .active ? store.resumeClock() : store.pauseClock() }
        .onDisappear { store.pauseClock() }
    }

    @ViewBuilder private var saveLine: some View {
        switch store.save {
        case .saved: EmptyView()
        case .saving: Text("Saving...").font(.caption).foregroundStyle(Slab.muted)
        case .waiting(let words):
            HStack {
                Text(words).font(.caption).foregroundStyle(Slab.danger)
                Spacer()
                Button("Retry save") { store.retrySave() }.font(.caption)
            }
        case .conflict(let words): Text(words).font(.caption).foregroundStyle(Slab.danger)
        }
    }

    @ViewBuilder private var content: some View {
        if let adding { addScreen(adding) }
        else {
            switch store.phase {
            case .loading: ProgressView("Opening your audit...").frame(maxWidth: .infinity).padding(.top, 60)
            case .failed(let words): Text(words).foregroundStyle(Slab.textSecondary)
            case .finished: finished
            case .photos: photoScreen
            case .checklist: checklist
            case .review:
                if let entry = store.entry, let draft = store.draft, let box = draft.box(caseID: entry.caseID, proposalID: entry.proposalID) {
                    BoxScreen(store: store, entry: entry, box: box, addMissed: { adding = "choose" })
                        .id("\(entry.caseID):\(entry.proposalID)")
                } else { checklist }
            }
        }
    }

    private var progress: some View {
        let settled = store.draft.map { store.queue.count - $0.waiting(queue: store.queue).count } ?? 0
        return Text("\(settled) of \(store.queue.count) checked").font(.caption.monospaced()).foregroundStyle(Slab.muted)
    }

    private var finished: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Your audit is finished").font(.title2.bold()).foregroundStyle(Slab.text)
            Text("Your grade is worked out from what you kept and added. It is on the comic's result.")
                .foregroundStyle(Slab.textSecondary)
            Button("See your result") { onFinished(); dismiss() }.buttonStyle(PrimaryButtonStyle())
        }
    }

    // MARK: adding a missed defect

    @ViewBuilder private func addScreen(_ target: String) -> some View {
        progress
        if target == "choose", let draft = store.draft {
            Text("Which photo is it on?").font(.title3.bold()).foregroundStyle(Slab.text)
            LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 12) {
                ForEach(draft.caseIDs, id: \.self) { caseID in
                    Button { adding = caseID } label: {
                        VStack {
                            if let image = store.images[caseID] { Image(uiImage: image).resizable().scaledToFit().frame(height: 140) }
                            else { ProgressView().frame(height: 140) }
                            Text(AuditWords.viewLabel(draft.view(caseID: caseID))).font(.footnote)
                        }
                    }
                }
            }
        } else if let draft = store.draft {
            Text("Draw a box on the \(AuditWords.viewLabel(draft.view(caseID: target)).lowercased())").font(.title3.bold()).foregroundStyle(Slab.text)
            Text("Press and drag across the damage. You pick what it is next.").font(.callout).foregroundStyle(Slab.textSecondary)
            if let image = store.images[target] {
                PhotoCrop(image: image, bbox: nil, marks: [], drawing: true, onDraw: { bbox in
                    store.addBox(caseID: target, bbox: bbox); adding = nil
                })
            } else { ProgressView() }
        }
        Button("Cancel") { adding = nil }.buttonStyle(.bordered)
    }

    // MARK: looking over each photo

    @ViewBuilder private var photoScreen: some View {
        if let draft = store.draft, draft.caseIDs.indices.contains(store.photoAt) {
            let caseID = draft.caseIDs[store.photoAt]
            let keptHere = draft.boxes(caseID: caseID).filter { $0.status == "accepted" && $0.family != "custom" }.map(\.bbox)
            Text("Photo \(store.photoAt + 1) of \(draft.caseIDs.count)").font(.caption.monospaced()).foregroundStyle(Slab.muted)
            Text("Look over the \(AuditWords.viewLabel(draft.view(caseID: caseID)).lowercased())").font(.title3.bold()).foregroundStyle(Slab.text)
            Text("Every box you kept is drawn on it. Look for anything missed: \((draft.guide?.checkByEye ?? AuditWords.byEye).joined(separator: ", ")), or damage with no box.")
                .font(.callout).foregroundStyle(Slab.textSecondary)
            if let image = store.images[caseID] {
                PhotoCrop(image: image, bbox: nil, marks: keptHere).id(caseID)
            } else { ProgressView().frame(maxWidth: .infinity, minHeight: 200) }
            Button("Nothing more on this photo") { store.nextPhoto() }.buttonStyle(PrimaryButtonStyle())
            HStack {
                Button("Back") { store.previousPhoto() }.buttonStyle(.bordered).disabled(store.photoAt == 0 && store.queue.isEmpty)
                Spacer()
                Button("Add something on this photo") { adding = caseID }.buttonStyle(.bordered)
            }
        }
    }

    // MARK: before finishing

    @ViewBuilder private var checklist: some View {
        if let draft = store.draft {
            let _ = store.revision
            let waiting = draft.waiting(queue: store.queue)
            let kept = draft.kept(queue: store.queue)
            let rejected = draft.caseIDs.flatMap { id in
                draft.boxes(caseID: id).filter { $0.status == "rejected" }.map { (id, $0) }
            }
            let byEye = (draft.guide?.checkByEye ?? AuditWords.byEye).joined(separator: ", ")
            progress
            Text("Before you finish").font(.title2.bold()).foregroundStyle(Slab.text)
            Panel {
                Picker("Page condition for this book", selection: Binding(get: { draft.pageCondition }, set: { value in
                    store.edit { $0.setPageCondition(value) }
                })) {
                    if draft.pageCondition.isEmpty { Text("Choose one condition").tag("") }
                    ForEach(AuditDraft.pageOptions, id: \.self) { value in
                        Text(AuditDraft.pageLabel(value)).tag(value)
                    }
                }.pickerStyle(.menu)
                Text("One answer applies to the whole book. Unknown keeps the original reading.").font(.caption)
            }
            if store.queue.isEmpty { Text("The app found nothing to check on this comic.").foregroundStyle(Slab.textSecondary) }
            Text("Everything that counts toward the grade (\(kept.count))").font(.headline).foregroundStyle(Slab.text)
            if kept.isEmpty { Text("Nothing is kept on this comic.").font(.callout).foregroundStyle(Slab.muted) }
            ForEach(Array(kept.enumerated()), id: \.offset) { _, item in
                Panel {
                    Text(keptLine(item, guide: draft.guide)).font(.callout)
                    HStack {
                        if item.automatic { Text("kept automatically").font(.caption).foregroundStyle(Slab.muted) }
                        Spacer()
                        Button("Look at it") { store.look(caseID: item.caseID, proposalID: item.box.id) }.font(.callout)
                    }
                }
            }
            if !rejected.isEmpty {
                DisclosureGroup("Rejected boxes (\(rejected.count))") {
                    ForEach(Array(rejected.enumerated()), id: \.offset) { _, item in
                        Button {
                            store.look(caseID: item.0, proposalID: item.1.id)
                        } label: {
                            Text("\(AuditWords.viewLabel(draft.view(caseID: item.0))) · \(AuditWords.whereOnCover(item.1.bbox)) · \(AuditWords.kindLabel(item.1.family, guide: draft.guide))")
                        }.font(.callout)
                    }
                }
            }
            Panel {
                Text("Check by eye: \(byEye).").font(.callout.weight(.semibold))
                Text("These can be easy to miss. Add any the app missed.").font(.callout)
                Button("Add a missed defect") { adding = "choose" }.font(.callout)
                Toggle("I have looked for these", isOn: $looked).font(.callout)
            }
            if !waiting.isEmpty {
                Text("\(waiting.count) \(waiting.count == 1 ? "box still needs" : "boxes still need") an answer.")
                    .font(.callout).foregroundStyle(Slab.danger)
                ForEach(waiting, id: \.at) { item in
                    HStack {
                        let box = draft.box(caseID: item.entry.caseID, proposalID: item.entry.proposalID)
                        Text([AuditWords.viewLabel(draft.view(caseID: item.entry.caseID)),
                              box.map { AuditWords.whereOnCover($0.bbox) }, box.map { AuditWords.kindLabel($0.family, guide: draft.guide) }]
                            .compactMap { $0 }.joined(separator: " · ")).font(.callout)
                        Spacer()
                        Button("Answer it") { store.answer(at: item.at) }.font(.callout)
                    }
                }
            }
            if let error = store.finishError { Text(error).font(.callout).foregroundStyle(Slab.danger) }
            Button(store.finishing ? "Finishing..." : "Finish and see grade") {
                Task {
                    await store.finish()
                    if store.phase == .finished { onFinished(); dismiss() }
                }
            }
                .buttonStyle(PrimaryButtonStyle())
                .disabled(!looked || draft.pageCondition.isEmpty || !waiting.isEmpty || store.finishing || isConflict)
                .accessibilityIdentifier("audit.finish")
            if !draft.caseIDs.isEmpty { Button("Back") { store.backFromChecklist() }.buttonStyle(.bordered) }
        }
    }

    private var isConflict: Bool { if case .conflict = store.save { return true }; return false }

    private func keptLine(_ item: KeptBox, guide: AuditGuide?) -> String {
        let box = item.box
        let kind = guide?.kinds[box.family]
        let amount: String
        if let answer = kind?.states?.first(where: { $0.id == box.attachmentState }) {
            amount = answer.label
        } else if let marker = kind?.bandState, box.attachmentState == marker, let band = box.severityBand,
                  let size = kind?.descriptions?[safe: band - 1] {
            amount = size
        } else if let band = box.severityBand, (guide?.bands ?? AuditWords.bandNames).indices.contains(band - 1) {
            amount = (guide?.bands ?? AuditWords.bandNames)[band - 1]
        } else { amount = "no band yet" }
        let many = (box.defectCount ?? 1) > 1 ? " · \(box.defectCount!)\(kind?.countBands != nil ? " ticks" : " in the box")" : ""
        return "\(AuditWords.viewLabel(item.view)) · \(AuditWords.whereOnCover(box.bbox)) · \(AuditWords.kindLabel(box.family, guide: guide)) · \(amount)\(many)"
    }
}

/// One box: the crop of the photo around it, the AI's note, and the questions.
private struct BoxScreen: View {
    @ObservedObject var store: GuidedAuditStore
    let entry: AuditQueueEntry
    let box: AuditBox
    let addMissed: () -> Void
    @State private var saidNo = false
    @State private var resizing: [Double]?
    @State private var fullNote = false

    private var guide: AuditGuide? { store.guide }
    private var draft: AuditDraft { store.draft! }
    private var current: AuditBox { draft.box(caseID: entry.caseID, proposalID: entry.proposalID) ?? box }

    @Environment(\.horizontalSizeClass) private var sizeClass

    var body: some View {
        let _ = store.revision
        // Wide (the iPhone Duo open, 15 Nov): the photo on the left, the questions beside it, as nothing scrolls away.
        if sizeClass == .regular {
            HStack(alignment: .top, spacing: 24) {
                VStack(alignment: .leading, spacing: 14) { photoPart }.frame(maxWidth: .infinity)
                VStack(alignment: .leading, spacing: 14) { answerPart }.frame(width: 380)
            }
        } else {
            VStack(alignment: .leading, spacing: 14) { photoPart; answerPart }
        }
    }

    @ViewBuilder private var photoPart: some View {
        let box = current
        let settledCount = store.queue.count - draft.waiting(queue: store.queue).count
            Text("\(settledCount) of \(store.queue.count) checked").font(.caption.monospaced()).foregroundStyle(Slab.muted)
            Text(AuditWords.viewLabel(draft.view(caseID: entry.caseID))).font(.caption).foregroundStyle(Slab.textSecondary)
            HStack {
                Text("\(AuditWords.whereOnCover(box.bbox)) · \(AuditWords.kindLabel(box.family, guide: guide))")
                    .font(.title3.bold()).foregroundStyle(Slab.text)
                if entry.doubtful {
                    Text("Needs your eye").font(.caption.weight(.semibold)).padding(.horizontal, 8).padding(.vertical, 3)
                        .background(Slab.raised).clipShape(Capsule())
                }
            }
            if let image = store.images[entry.caseID] {
                PhotoCrop(image: image, bbox: box.bbox, marks: [box.bbox], view: resizing, drawing: resizing != nil,
                          outline: store.coverOutlines[entry.caseID],
                          onDraw: { next in store.edit { $0.resize(caseID: entry.caseID, proposalID: entry.proposalID, to: next) } })
            } else { ProgressView("Loading the photo...").frame(maxWidth: .infinity, minHeight: 220) }
            if resizing != nil {
                Text("Drag across just the damage. Draw again to change it.").font(.caption).foregroundStyle(Slab.textSecondary)
                HStack {
                    Button("Put the box back as it was") { store.edit { $0.putBoxBack(caseID: entry.caseID, proposalID: entry.proposalID) } }
                        .disabled(box.bbox == box.originalBbox)
                    Spacer()
                    Button("Done resizing") { resizing = nil }
                }.font(.callout)
            } else {
                Button("Resize the box") { resizing = box.bbox }.font(.callout)
            }
    }

    @ViewBuilder private func flatMatch(_ box: AuditBox) -> some View {
        if let flatID = draft.flatCaseID(for: entry.caseID), box.family != "custom" {
            let targets = draft.flatChoices(caseID: entry.caseID, proposalID: entry.proposalID)
            if !targets.isEmpty || box.viewMatch != "auto" {
                let selected = targets.first { "same:" + $0.id == box.viewMatch }
                Panel {
                    Picker("Match to the flat photo", selection: Binding(get: { box.viewMatch }, set: { value in
                        store.edit { $0.setViewMatch(caseID: entry.caseID, proposalID: entry.proposalID, choice: value) }
                    })) {
                        if box.viewMatch.hasPrefix("same:") && selected == nil { Text("Review this match").tag(box.viewMatch) }
                        Text("Match automatically").tag("auto")
                        Text("Different damage · count separately").tag("distinct")
                        ForEach(Array(targets.enumerated()), id: \.element.id) { index, target in
                            Text("Same as \(index + 1) · \(AuditWords.whereOnCover(target.bbox))").tag("same:" + target.id)
                        }
                    }.pickerStyle(.menu)
                    if let selected, let image = store.images[flatID] {
                        PhotoCrop(image: image, bbox: selected.bbox, marks: [selected.bbox]).id(selected.id)
                    }
                    if box.viewMatch.hasPrefix("same:") && selected == nil {
                        Text("The flat box changed or is already paired. Choose again.").foregroundStyle(Slab.danger)
                    }
                    Text("A matched pair counts once at the stronger severity. Both photos stay in the review.").font(.caption)
                }
            }
        }
    }

    @ViewBuilder private var answerPart: some View {
        let box = current
        let kindGuide = guide?.kinds[box.family]
        let rejecting = box.status == "rejected" || saidNo
        let keeping = box.status == "accepted" && !saidNo
        let settled = draft.isSettled(caseID: entry.caseID, proposalID: entry.proposalID)
            if !box.vlmNotes.isEmpty { note(box.vlmNotes) }

            question("Is this damage on the comic?") {
                HStack {
                    answer("Yes, it is damage", on: keeping) {
                        saidNo = false
                        store.edit { $0.keep(caseID: entry.caseID, proposalID: entry.proposalID) }
                    }
                    answer("No", on: rejecting) { saidNo = true }
                }
            }

            if rejecting { whyNot(box) }

            if keeping {
                question("What kind of damage?") {
                    Picker("Kind", selection: Binding(get: { box.family }, set: { family in
                        store.edit { $0.setFamily(caseID: entry.caseID, proposalID: entry.proposalID, family: family) }
                    })) {
                        ForEach(Array(Set((guide?.offered ?? []) + [box.family])).sorted { a, b in
                            (guide?.offered.firstIndex(of: a) ?? 99) < (guide?.offered.firstIndex(of: b) ?? 99)
                        }, id: \.self) { Text(AuditWords.kindLabel($0, guide: guide)).tag($0) }
                    }.pickerStyle(.menu)
                }
                if let guidance = kindGuide?.guidance {
                    Text(guidance).font(.callout).foregroundStyle(Slab.muted)
                }
                if box.family == "missing_piece" {
                    ForEach([1, 2], id: \.self) { band in
                        Button(band == 1 ? "Chip up to 1/8 in" : "Chip over 1/8 in to 1/4 in") {
                            store.edit {
                                $0.setFamily(caseID: entry.caseID, proposalID: entry.proposalID, family: "tear_chip")
                                $0.setSeverity(caseID: entry.caseID, proposalID: entry.proposalID, band: band)
                            }
                        }.buttonStyle(.bordered)
                    }
                } else if box.family == "tear_chip" {
                    Button("Paper missing over 1/4 in") {
                        store.edit { $0.setFamily(caseID: entry.caseID, proposalID: entry.proposalID, family: "missing_piece") }
                    }.buttonStyle(.bordered)
                }
                flatMatch(box)
                if box.family == "detached_cover" {
                    question("How far off is the cover?") {
                        ForEach(kindGuide?.states ?? [], id: \.id) { state in
                            choice(state.label, on: box.attachmentState == state.id) {
                                store.edit { $0.setAttachment(caseID: entry.caseID, proposalID: entry.proposalID, state: state.id) }
                            }
                        }
                    }
                } else if box.family == "spine_issue" || kindGuide?.countBands != nil {
                    Panel {
                        if let band = box.severityBand, box.defectCount != nil, (1...5).contains(band) {
                            Text((guide?.bands ?? AuditWords.bandNames)[band - 1]).font(.headline)
                            if let words = kindGuide?.descriptions?[safe: band - 1] { Text(words).font(.callout) }
                        } else {
                            Text("Count the ticks before continuing.").font(.headline)
                        }
                        Text("The band comes from how many ticks you count.").font(.caption).foregroundStyle(Slab.muted)
                    }
                } else {
                    question("How bad is it?") {
                        ForEach(Array((guide?.bands ?? AuditWords.bandNames).enumerated()), id: \.offset) { position, name in
                            choice(name, detail: kindGuide?.descriptions?[safe: position], on: box.severityBand == position + 1 && box.attachmentState == kindGuide?.bandState) {
                                store.edit { $0.setSeverity(caseID: entry.caseID, proposalID: entry.proposalID, band: position + 1) }
                            }
                        }
                        ForEach(kindGuide?.states ?? [], id: \.id) { state in
                            choice(state.label, on: box.attachmentState == state.id) {
                                store.edit { $0.setAttachment(caseID: entry.caseID, proposalID: entry.proposalID, state: state.id) }
                            }
                        }
                    }
                }
                if kindGuide?.asksColourBreak == true {
                    question("Is the colour broken along it? A white or pale line means it is.") {
                        HStack {
                            answer("Yes", on: box.colorBreak == .yes) { setColour(.yes) }
                            answer("No", on: box.colorBreak == .no) { setColour(.no) }
                            answer("Not sure", on: box.colorBreak == .notSure) { setColour(.notSure) }
                        }
                    }
                }
                if box.family != "detached_cover" && kindGuide?.states?.contains(where: { $0.id == box.attachmentState }) != true {
                    let count = box.defectCount ?? 1
                    question(box.family == "spine_issue" || kindGuide?.countBands != nil ? "How many ticks are in the box?" : "How many like this are in the box?") {
                        if box.family == "spine_issue" && box.defectCount == nil {
                            Button("Confirm 1 tick") { setCount(1) }.buttonStyle(.bordered)
                        }
                        HStack(spacing: 20) {
                            Button { setCount(count - 1) } label: { Image(systemName: "minus.circle.fill").font(.title) }
                                .disabled(count <= 1).accessibilityLabel("One fewer")
                            Text("\(count)").font(.title2.monospaced().bold()).frame(minWidth: 40)
                            Button { setCount(count + 1) } label: { Image(systemName: "plus.circle.fill").font(.title) }
                                .disabled(count >= 50).accessibilityLabel("One more")
                        }
                    }
                }
            }

            HStack {
                Button("Back") { store.back() }.buttonStyle(.bordered).disabled(store.index == 0)
                Spacer()
                Button("Next") { store.next() }.buttonStyle(.borderedProminent).disabled(!settled || (saidNo && box.status != "rejected"))
                    .accessibilityIdentifier("audit.next")
            }
            Button("Add a missed defect", action: addMissed).font(.callout)
            if draft.automaticCount > 0 {
                Text("\(draft.automaticCount) \(draft.automaticCount == 1 ? "box was" : "boxes were") settled automatically.")
                    .font(.caption).foregroundStyle(Slab.muted)
            }
    }

    @ViewBuilder private func whyNot(_ box: AuditBox) -> some View {
        question("Why not?") {
            ForEach(AuditWords.reasons, id: \.id) { reason in
                choice(reason.label, on: box.status == "rejected" && box.rejectionReason == reason.id) {
                    store.edit { $0.turnDown(caseID: entry.caseID, proposalID: entry.proposalID, reason: reason.id) }
                }
            }
            if box.status == "rejected", box.rejectionReason == "rejected_duplicate", box.duplicateResolution == "linked",
               !draft.isSettled(caseID: entry.caseID, proposalID: entry.proposalID),
               let lost = draft.box(caseID: entry.caseID, proposalID: box.canonicalProposalID ?? "") {
                Text("The box you said this is the same as (\(AuditWords.whereOnCover(lost.bbox)) · \(AuditWords.kindLabel(lost.family, guide: guide))) no longer counts. Pick the box it is the same as now, or another reason.")
                    .font(.callout).foregroundStyle(Slab.danger)
            }
            if box.status == "rejected" && box.rejectionReason == "rejected_duplicate" {
                let others = draft.duplicateTargets(caseID: entry.caseID, proposalID: entry.proposalID)
                if others.isEmpty {
                    Text("Keep the other box first, then come back to this one.").font(.callout).foregroundStyle(Slab.textSecondary)
                } else {
                    Text("Which box is it the same as?").font(.callout.weight(.semibold))
                    ForEach(others) { other in
                        choice("\(AuditWords.whereOnCover(other.bbox)) · \(AuditWords.kindLabel(other.family, guide: guide))",
                               on: box.duplicateResolution == "linked" && box.canonicalProposalID == other.id) {
                            store.edit { $0.sameAs(caseID: entry.caseID, proposalID: entry.proposalID, otherID: other.id) }
                        }
                    }
                }
            }
            if box.status == "rejected" && box.rejectionReason == "other" {
                TextField("What is it?", text: Binding(get: { box.reviewerNote }, set: { text in
                    store.edit { $0.setNote(caseID: entry.caseID, proposalID: entry.proposalID, note: text) }
                })).slabField()
            }
        }
    }

    private func setColour(_ value: ColorBreak) { store.edit { $0.setColorBreak(caseID: entry.caseID, proposalID: entry.proposalID, value: value) } }
    private func setCount(_ value: Int) { store.edit { $0.setCount(caseID: entry.caseID, proposalID: entry.proposalID, count: value) } }

    /// The AI's note in plain words; the note as sent folded away (Robert, 15 Nov).
    @ViewBuilder private func note(_ text: String) -> some View {
        let summary = AINote.summarize(text)
        let summarized = summary.saw != nil || summary.verdict != nil || summary.foundBy != nil
        Panel {
            if summarized {
                if let saw = summary.saw { Text(saw).font(.callout) }
                if let verdict = summary.verdict { Text(verdict).font(.callout.weight(.semibold)) }
                if let by = summary.foundBy { Text("Found by \(by)").font(.caption).foregroundStyle(Slab.muted) }
                if !(summary.saw == text.trimmingCharacters(in: .whitespacesAndNewlines) && summary.verdict == nil && summary.foundBy == nil) {
                    DisclosureGroup("Show the full AI notes", isExpanded: $fullNote) { Text(text).font(.caption) }.font(.caption)
                }
            } else { Text(text).font(.callout) }
        }
    }

    private func question<Content: View>(_ title: String, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title).font(.callout.weight(.semibold)).foregroundStyle(Slab.text)
            content()
        }
    }

    private func answer(_ title: String, on: Bool, _ action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).font(.callout.weight(.semibold)).frame(maxWidth: .infinity, minHeight: 40)
                .foregroundStyle(on ? Slab.onAccent : Slab.text)
                .background(on ? Slab.accent : Slab.surface)
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(on ? Slab.accent : Slab.border))
                .clipShape(RoundedRectangle(cornerRadius: 8))
        }
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    private func choice(_ title: String, detail: String? = nil, on: Bool, _ action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: on ? "largecircle.fill.circle" : "circle").foregroundStyle(on ? Slab.accent : Slab.muted)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.callout.weight(.semibold)).foregroundStyle(Slab.text).multilineTextAlignment(.leading)
                    if let detail, !detail.isEmpty { Text(detail).font(.caption).foregroundStyle(Slab.textSecondary) }
                }
                Spacer(minLength: 0)
            }
            .padding(10)
            .background(on ? Slab.raised : Slab.surface)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(on ? Slab.accent : Slab.border))
            .clipShape(RoundedRectangle(cornerRadius: 8))
        }
        .accessibilityAddTraits(on ? .isSelected : [])
    }
}

/// The photo, cropped to a box with room around it (or whole), boxes drawn on it. Zoom up to four times and drag to
/// look around; in drawing mode a drag draws a box instead (the web's BoxView and DrawSurface).
struct PhotoCrop: View {
    let image: UIImage
    let bbox: [Double]?
    let marks: [[Double]]
    var view: [Double]? = nil
    var drawing = false
    var outline: [[Double]]? = nil
    var onDraw: (([Double]) -> Void)? = nil
    @State private var zoom: CGFloat = 1
    @State private var at = CGPoint(x: 0.5, y: 0.5)
    @State private var dragFrom: CGPoint?
    @State private var sketch: (CGPoint, CGPoint)?

    private let canvas = AuditWords.canvas

    var body: some View {
        let aspect = image.size.width / max(image.size.height, 1)
        let crop = cropRect(aspect: aspect)
        VStack(spacing: 6) {
            HStack {
                Button { zoom = max(1, zoom - 0.5) } label: { Image(systemName: "minus.magnifyingglass") }.disabled(zoom <= 1)
                Text("\(Int(zoom * 100))%").font(.caption.monospaced())
                Button { zoom = min(4, zoom + 0.5) } label: { Image(systemName: "plus.magnifyingglass") }.disabled(zoom >= 4)
                Spacer()
                if zoom > 1 && !drawing { Text("Drag the photo to move it.").font(.caption).foregroundStyle(Slab.muted) }
            }
            GeometryReader { geo in
                let size = geo.size
                let shift = CGPoint(x: -at.x * (zoom - 1) * size.width, y: -at.y * (zoom - 1) * size.height)
                ZStack(alignment: .topLeading) {
                    Image(uiImage: image).resizable()
                        .frame(width: size.width * canvas / crop.width * zoom, height: size.height * canvas / crop.height * zoom)
                        .offset(x: -crop.minX / crop.width * size.width * zoom + shift.x, y: -crop.minY / crop.height * size.height * zoom + shift.y)
                    ForEach(Array(marks.enumerated()), id: \.offset) { _, mark in
                        if mark.count == 4 { frame(mark, crop: crop, size: size, shift: shift, color: Slab.accent) }
                    }
                    if let sketch {
                        let a = toCanvas(sketch.0, crop: crop, size: size), b = toCanvas(sketch.1, crop: crop, size: size)
                        frame([min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y)].map { Double($0) }, crop: crop, size: size, shift: shift, color: .yellow)
                    }
                }
                .frame(width: size.width, height: size.height, alignment: .topLeading)
                .clipped()
                .contentShape(Rectangle())
                .gesture(DragGesture(minimumDistance: 2).onChanged { drag in
                    if drawing { sketch = (drag.startLocation, drag.location); return }
                    guard zoom > 1 else { return }
                    let from = dragFrom ?? at
                    if dragFrom == nil { dragFrom = at }
                    at = CGPoint(x: min(1, max(0, from.x - drag.translation.width / ((zoom - 1) * size.width))),
                                 y: min(1, max(0, from.y - drag.translation.height / ((zoom - 1) * size.height))))
                }.onEnded { drag in
                    dragFrom = nil
                    guard drawing else { return }
                    sketch = nil
                    let a = toCanvas(drag.startLocation, crop: crop, size: size), b = toCanvas(drag.location, crop: crop, size: size)
                    let box = [min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y)].map { Double($0.rounded()) }
                    if box[2] - box[0] >= AuditWords.smallestDrawnBox && box[3] - box[1] >= AuditWords.smallestDrawnBox { onDraw?(box) }
                }, including: drawing || zoom > 1 ? .all : .subviews)   // at 100% a drag scrolls the page
                .accessibilityLabel(drawing ? "Drag across just the damage" : "The photo")
            }
            .aspectRatio(crop.width * aspect / crop.height, contentMode: .fit)
            .background(Color.black)
            .clipShape(RoundedRectangle(cornerRadius: 8))
            .frame(maxWidth: .infinity, maxHeight: 460)
        }
    }

    /// The part of the photo to show, in canvas units: the box with room around it, never a sliver.
    private func cropRect(aspect: CGFloat) -> CGRect {
        guard let basis = view ?? bbox, basis.count == 4 else { return CGRect(x: 0, y: 0, width: canvas, height: canvas) }
        let (x1, y1, x2, y2) = (basis[0], basis[1], basis[2], basis[3])
        let padX = max((x2 - x1) * 0.6, 70), padY = max((y2 - y1) * 0.6, 70)
        let spanX = x2 - x1 + 2 * padX, spanY = y2 - y1 + 2 * padY
        let wantX = max(spanX, (spanY * 0.5) / Double(aspect)), wantY = max(spanY, spanX * 0.5 * Double(aspect))
        let clamp = { (v: Double) in min(canvas, max(0, v)) }
        let left = clamp((x1 + x2) / 2 - wantX / 2), top = clamp((y1 + y2) / 2 - wantY / 2)
        let width = max(1, clamp((x1 + x2) / 2 + wantX / 2) - left), height = max(1, clamp((y1 + y2) / 2 + wantY / 2) - top)
        return CGRect(x: left, y: top, width: width, height: height)
    }

    private func toCanvas(_ point: CGPoint, crop: CGRect, size: CGSize) -> CGPoint {
        let shiftX = at.x * (zoom - 1) * size.width, shiftY = at.y * (zoom - 1) * size.height
        let x = crop.minX + (point.x + shiftX) / (zoom * size.width) * crop.width
        let y = crop.minY + (point.y + shiftY) / (zoom * size.height) * crop.height
        return CGPoint(x: min(canvas, max(0, x)), y: min(canvas, max(0, y)))
    }

    private func frame(_ box: [Double], crop: CGRect, size: CGSize, shift: CGPoint, color: Color) -> some View {
        let x = (box[0] - crop.minX) / crop.width * size.width * zoom + shift.x
        let y = (box[1] - crop.minY) / crop.height * size.height * zoom + shift.y
        let w = (box[2] - box[0]) / crop.width * size.width * zoom
        let h = (box[3] - box[1]) / crop.height * size.height * zoom
        return Rectangle().stroke(color, lineWidth: 2).frame(width: max(w, 1), height: max(h, 1)).offset(x: x, y: y)
    }
}

extension Array {
    subscript(safe index: Int) -> Element? { indices.contains(index) ? self[index] : nil }
}

private func hideKeyboard() {
    UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
}
