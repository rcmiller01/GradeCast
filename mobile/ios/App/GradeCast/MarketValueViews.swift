import GradeCastKit
import SwiftUI

/// One comic of the collection (15 Nov): its name and grade, its PriceCharting market value, and its grading
/// result when it was graded here. "Get today's prices" is the page's one primary action.
struct BookPage: View {
    let item: CollectionItem

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                HStack(alignment: .top, spacing: 16) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(item.displayName).font(.title2.bold()).foregroundStyle(Slab.text)
                        let detail = [item.publisher, item.year.map(String.init)].compactMap { $0 }.joined(separator: " · ")
                        if !detail.isEmpty { Text(detail).font(.callout).foregroundStyle(Slab.textSecondary) }
                    }
                    Spacer()
                    if let grade = item.grade { GradeBadge(grade: String(format: "%.1f", grade), short: nil) }
                }
                if let previous = item.previousGrade {
                    Text("Review in progress · Previous grade \(String(format: "%.1f", previous))")
                } else {
                    MarketValueSection(itemID: item.id)
                }
                if let id = item.captureSubmissionID {
                    NavigationLink(value: ScanRoute.result(id)) {
                        Text(item.previousGrade == nil ? "Your grading result" : "View review")
                    }
                }
            }
            .padding(24)
            .frame(maxWidth: 700, alignment: .leading)
            .readableColumn(700)
        }
        .background(Slab.page.ignoresSafeArea())
        .navigationBarTitleDisplayMode(.inline)
    }
}

/// The comic's market value, as the web's MarketValueCard shows it. Nothing at all while loading, when this
/// account may not see values (404) or when it cannot be read. Picking the PriceCharting comic is on the web.
struct MarketValueSection: View {
    @EnvironmentObject private var app: AppModel
    let itemID: String
    @State private var answer: MarketValueAnswer?
    @State private var busy = false
    @State private var problem: String?

    var body: some View {
        // A zero-height stack, not an empty Group: SwiftUI never shows an empty Group, so its .task never ran and the
        // value was never asked for (found on the simulator, 15 Nov).
        VStack(spacing: 0) {
            if let answer { card(answer) } else { Color.clear.frame(height: 0) }
        }
        .task(id: itemID) {
            answer = (try? await app.captureAPI.marketValue(itemID)) ?? nil
        }
    }

    @ViewBuilder private func card(_ answer: MarketValueAnswer) -> some View {
        Panel {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("Market value").font(.headline)
                Text("PriceCharting").font(.caption).foregroundStyle(Slab.muted)
            }
            .accessibilityElement(children: .combine)
            if answer.match.isMatched {
                if let value = answer.value {
                    ForEach(Array(MarketValueWords.lines(value).enumerated()), id: \.offset) { _, line in
                        if line.isValue { Divider().overlay(Slab.border) }
                        HStack {
                            Text(line.label).foregroundStyle(line.isValue ? Slab.text : Slab.textSecondary)
                            Spacer()
                            Text(line.amount).font(.body.monospacedDigit().monospaced())
                                .foregroundStyle(Slab.text)
                        }
                        .fontWeight(line.isValue ? .semibold : .regular)
                        .accessibilityElement(children: .combine)
                    }
                    ForEach(MarketValueWords.notes(value), id: \.self) { note in
                        Text(note).font(.caption).foregroundStyle(Slab.muted)
                    }
                    MarketValueChartView(history: answer.history)
                } else if let words = MarketValueWords.withoutValue(answer) {
                    Text(words).foregroundStyle(Slab.textSecondary)
                }
                Text(MarketValueWords.matched(answer)).font(.callout).foregroundStyle(Slab.textSecondary)
                Button {
                    Task { await refresh() }
                } label: {
                    if busy { ProgressView() } else { Text(MarketValueWords.refresh) }
                }
                .buttonStyle(PrimaryButtonStyle())
                .disabled(busy)
                .padding(.top, 4)
            } else {
                if answer.match.state == "no_match" { Text(MarketValueWords.saidNone).foregroundStyle(Slab.textSecondary) }
                Text(MarketValueWords.pickOnWeb).foregroundStyle(Slab.textSecondary)
            }
            if let problem { Text(problem).font(.callout).foregroundStyle(Slab.danger) }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Market value")
    }

    private func refresh() async {
        busy = true; problem = nil
        defer { busy = false }
        do { answer = try await app.captureAPI.refreshMarketValue(itemID) }
        catch { problem = (error as? LocalizedError)?.errorDescription ?? "Something went wrong. Try again." }
    }
}

/// The value over time, from the second day on, with the change, high and low in words. The line is drawn in
/// a secondary text colour: teal is for actions and the grade bands only ever show a grade.
struct MarketValueChartView: View {
    let history: [MarketPoint]

    var body: some View {
        switch MarketChart.state(history) {
        case .nothing:
            EmptyView()
        case .waiting(let words):
            Text(words).font(.caption).foregroundStyle(Slab.muted)
        case .chart(let chart):
            VStack(alignment: .leading, spacing: 6) {
                GeometryReader { space in
                    let inset: CGFloat = 4
                    let width = space.size.width - 2 * inset, height = space.size.height - 2 * inset
                    let at = { (point: MarketChart.Point) in
                        CGPoint(x: inset + point.x * width, y: inset + point.y * height)
                    }
                    ZStack {
                        Path { path in
                            for (index, point) in chart.points.enumerated() {
                                if index == 0 { path.move(to: at(point)) } else { path.addLine(to: at(point)) }
                            }
                        }
                        .stroke(Slab.textSecondary, style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
                        ForEach(Array(chart.points.enumerated()), id: \.offset) { _, point in
                            Circle().fill(Slab.surface).overlay(Circle().stroke(Slab.textSecondary, lineWidth: 1.5))
                                .frame(width: 5, height: 5).position(at(point))
                        }
                    }
                }
                .frame(height: 120)
                .accessibilityElement()
                .accessibilityLabel(chart.description)
                .accessibilityAddTraits(.isImage)
                ViewThatFits {
                    HStack(spacing: 12) { captions(chart) }
                    VStack(alignment: .leading, spacing: 2) { captions(chart) }
                }
                .font(.caption.monospaced())
                .foregroundStyle(Slab.muted)
            }
        }
    }

    @ViewBuilder private func captions(_ chart: MarketChart) -> some View {
        Text(chart.change).fontWeight(.semibold).foregroundStyle(Slab.textSecondary)
        Text(chart.high)
        Text(chart.low)
    }
}
