import GradeCastKit
import SwiftUI

/// Where a comic stands, in the server's terms (alpha plan M5.4, M5.7), worded as on Android. A grade is shown
/// only once its owner's audit is complete and locked; the audit itself is on the web.
struct ResultView: View {
    @EnvironmentObject private var app: AppModel
    @Environment(\.openURL) private var openURL
    let submissionID: String
    @State private var result: CaptureResult?
    @State private var scale: GradeScale?
    @State private var error: String?
    @State private var auditing = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if let result { body(result) }
                else if let error {
                    Text(error).foregroundStyle(Slab.textSecondary)
                    Button("Try again") { Task { await load() } }
                } else { ProgressView("Loading your result...") }
                Button("Report a problem on the web") { web("results/\(submissionID)") }.font(.callout)
            }
            .padding(24)
            .frame(maxWidth: 700, alignment: .leading)
            .readableColumn(700)
        }
        .background(Slab.page.ignoresSafeArea())
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await load() }
        .task { await load() }
        .navigationDestination(isPresented: $auditing) {
            GuidedAuditView(app: app, submissionID: submissionID, onFinished: { Task { await load() } })
        }
        .onChange(of: auditing) { _, open in if !open { Task { await load() } } }
    }

    @ViewBuilder private func body(_ result: CaptureResult) -> some View {
        let name = result.name
        switch result.state {
        case "ready":
            Text("YOUR RESULT").font(.caption.monospaced()).foregroundStyle(Slab.accent)
            Text(name ?? "Your comic").font(.title2.bold()).foregroundStyle(Slab.text)
            HStack(spacing: 16) {
                if let grade = result.grade { GradeBadge(grade: grade, short: scale?.rung(for: grade)?.short) }
                VStack(alignment: .leading, spacing: 4) {
                    Text("Your grade, locked after your audit").font(.subheadline.weight(.semibold)).foregroundStyle(Slab.text)
                    if let counts = result.counts { Text(changes(counts)).font(.callout).foregroundStyle(Slab.textSecondary) }
                }
            }
            if let summary = result.reviewSummary {
                Panel {
                    Text("Observations \(summary.observedBoxes) · Pairs \(summary.linkedPairs) · Counted boxes \(summary.countedBoxes)")
                        .font(.callout.weight(.medium))
                    Text("Page condition · \(AuditDraft.pageLabel(summary.page))").font(.callout)
                    if !summary.changes.isEmpty {
                        let reference = summary.comparedTo == "prior_review" ? "previous review" : "initial findings"
                        DisclosureGroup("Changes from the \(reference) (\(summary.changes.count))") {
                            ForEach(Array(summary.changes.enumerated()), id: \.offset) { _, change in
                                Text(change).font(.caption)
                            }
                        }
                    }
                }
            }
            Text("What your audit found").font(.headline).foregroundStyle(Slab.text)
            if result.defects.isEmpty { Text("Your audit kept no findings and rejected none.").foregroundStyle(Slab.textSecondary) }
            ForEach(Self.views, id: \.0) { view, label in
                let rows = result.defects.filter { $0.view == view }
                if !rows.isEmpty {
                    Panel {
                        Text(label).font(.subheadline.weight(.semibold))
                        ForEach(rows) { row in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(row.label)
                                if let note = row.gradeNote { Text(note).font(.caption.weight(.medium)) }
                                Text([row.status, row.state ?? row.severity, row.count.map { "\($0) in this box" }]
                                    .compactMap { $0 }.joined(separator: " · "))
                                    .font(.caption).foregroundStyle(Slab.muted)
                            }
                        }
                    }
                }
            }
            if !result.checkByEye.isEmpty {
                Panel {
                    Text("Check by eye").font(.subheadline.weight(.semibold))
                    Text("These can be easy to miss, even when the app suggests some.").font(.caption).foregroundStyle(Slab.muted)
                    ForEach(result.checkByEye, id: \.self) { Text("· \($0)") }
                }
            }
            if !result.notChecked.isEmpty || result.disclaimer != nil {
                Panel {
                    if !result.notChecked.isEmpty { Text("Not checked: \(result.notChecked.joined(separator: ", ")).") }
                    if let disclaimer = result.disclaimer { Text(disclaimer).font(.callout) }
                }
            }
            if let cost = result.cost { CostPanel(cost: cost) }
            Button("See your audit on the web") { web("audit-queue/\(result.submissionID)") }.buttonStyle(.bordered)
        case "needs_lock":
            Text("Working out your grade").font(.title2.bold()).foregroundStyle(Slab.text)
            if let name { Text(name).font(.headline) }
            Text("Your audit is complete. Your grade is being worked out from what you kept and added.")
            if let cost = result.cost { CostPanel(cost: cost) }
        case "needs_audit":
            Text("Your audit comes first").font(.title2.bold()).foregroundStyle(Slab.text)
            if let name { Text(name).font(.headline) }
            Text("The app has finished looking at your photos. The grade comes from your own audit of what it found, so there is no grade to show yet. The audit asks about one box at a time.")
                .foregroundStyle(Slab.textSecondary)
            if let reviewed = result.reviewed, let total = result.total { Text("\(reviewed) of \(total) findings checked so far.") }
            Button((result.reviewed ?? 0) > 0 ? "Continue your audit" : "Start your audit") { auditing = true }
                .buttonStyle(PrimaryButtonStyle()).accessibilityIdentifier("result.audit")
            Button("Audit on the web instead") { web("audit-queue/\(result.submissionID)") }.font(.callout)
            if let cost = result.cost { CostPanel(cost: cost) }
        case "processing":
            Text("Your comic is being assessed").font(.title2.bold()).foregroundStyle(Slab.text)
            Text(result.emailWhenReady
                 ? "Pull down to check again. You can also leave it: we will email you when your comic is ready to check, and your audit will be waiting."
                 : "Pull down to check again. You can leave it and come back; your audit will be waiting.")
                .foregroundStyle(Slab.textSecondary)
        case "failed" where result.paused:
            Text("This comic is paused").font(.title2.bold()).foregroundStyle(Slab.text)
            if let name { Text(name).font(.headline) }
            if let message = result.failure?.message, !message.isEmpty { Text(message) }
            Text("Resuming grades the comic again from the start, so model calls already made for it are paid for again.")
                .foregroundStyle(Slab.textSecondary)
            Button("Set up your key on the web") { web("settings") }.buttonStyle(PrimaryButtonStyle())
            Button("Resume it on the web") { web("audit-queue") }.buttonStyle(.bordered)
        case "failed":
            Text("This comic could not be assessed").font(.title2.bold()).foregroundStyle(Slab.text)
            if let name { Text(name).font(.headline) }
            Text(result.failure?.message.isEmpty == false ? result.failure!.message
                 : "Something went wrong while your photos were being assessed. Your originals are saved.")
            Button("See what to do on the web") { web("audit-queue") }.buttonStyle(.bordered)
        case "uploading":
            Text("This comic is not fully uploaded").font(.title2.bold()).foregroundStyle(Slab.text)
            Text("Some photos are still missing, so nothing has been assessed yet.")
        default:
            Text("This comic is in a state this version of the app does not know. Open it on the web.")
        }
    }

    static let views = [("front_flat", "Front cover"), ("back_flat", "Back cover"), ("front_angled", "Front cover, angled"),
                        ("back_angled", "Back cover, angled"), ("centerfold", "Centerfold")]

    private func changes(_ counts: ResultCounts) -> String {
        [counts.kept.map { "\($0) kept" }, counts.rejected.map { "\($0) rejected" }, counts.added.map { "\($0) added" }]
            .compactMap { $0 }.joined(separator: ", ")
    }

    private func web(_ path: String) { openURL(app.config.web.appendingPathComponent(path)) }

    private func load() async {
        do {
            result = try await app.captureAPI.result(submissionID)
            error = nil
            if scale == nil { scale = try? await app.captureAPI.gradeScale() }
        } catch { self.error = (error as? LocalizedError)?.errorDescription }
    }
}

/// What the comic's model calls cost (M2.10, M5.7): a figure only on the owner's own key.
struct CostPanel: View {
    let cost: ResultCost
    var body: some View {
        Panel {
            Text("What this comic cost").font(.subheadline.weight(.semibold))
            let calls = (cost.calls ?? 0) == 1 ? "1 model call" : "\(cost.calls ?? 0) model calls"
            if cost.paidBy != "you" {
                Text("This comic was graded on GradeCast's key, at no cost to you, across \(calls).")
            } else if let usd = cost.costUSD, usd > 0 {
                let atLeast = cost.costComplete == false ? "at least " : ""
                Text("This comic cost \(atLeast)\(usd.formatted(.currency(code: "USD"))) on your own model key, paid to OpenRouter, across \(calls).")
            } else {
                Text("This comic was graded on your own model key, across \(calls). OpenRouter did not report what they cost; your OpenRouter activity page has the amount.")
            }
        }
    }
}

/// The grade, its served short code, and its band colour beside it (the number is always printed).
struct GradeBadge: View {
    let grade: String
    let short: String?
    var body: some View {
        let band = Slab.band(for: Double(grade) ?? 0)
        VStack(spacing: 0) {
            Text(grade).font(.system(size: 30, weight: .bold, design: .monospaced))
            if let short { Text(short).font(.caption.monospaced().weight(.semibold)) }
        }
        .foregroundStyle(band.1)
        .frame(minWidth: 76, minHeight: 64)
        .padding(.horizontal, 6)
        .background(band.0)
        .clipShape(RoundedRectangle(cornerRadius: 10))
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Grade \(grade)\(short.map { ", \($0)" } ?? "")")
    }
}

struct Panel<Content: View>: View {
    @ViewBuilder let content: Content
    var body: some View {
        VStack(alignment: .leading, spacing: 6) { content }
            .foregroundStyle(Slab.text)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(14)
            .background(Slab.surface)
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Slab.border))
            .clipShape(RoundedRectangle(cornerRadius: 10))
    }
}
