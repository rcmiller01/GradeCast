import GradeCastKit
import SwiftUI

/// The Collection tab (alpha plan M5.4): History (every comic sent, newest first), the collection and the
/// wantlist, read from the server. Changing them is done on the web for now.
struct CollectionHome: View {
    enum Section: String, CaseIterable, Identifiable {
        case history = "History", collection = "Collection", wantlist = "Wantlist"
        var id: String { rawValue }
    }
    @State private var section: Section = .history

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Picker("Show", selection: $section) {
                    ForEach(Section.allCases) { Text($0.rawValue).tag($0) }
                }
                .pickerStyle(.segmented)
                .padding(.horizontal, 16).padding(.vertical, 8)
                switch section {
                case .history: HistoryList()
                case .collection: CollectionList(wanted: false)
                case .wantlist: CollectionList(wanted: true)
                }
            }
            .background(Slab.page.ignoresSafeArea())
            .navigationTitle("Collection")
            .navigationDestination(for: ScanRoute.self) { route in
                switch route {
                case .result(let id): ResultView(submissionID: id)
                case .job(let id): JobProgressView(jobID: id, open: { _ in })
                }
            }
        }
    }
}

struct HistoryList: View {
    @EnvironmentObject private var app: AppModel
    @State private var items: [HistoryItem] = []
    @State private var next: String?
    @State private var loaded = false
    @State private var error: String?

    var body: some View {
        List {
            if let error { Text(error).foregroundStyle(Slab.textSecondary) }
            if loaded && items.isEmpty && error == nil {
                Text("No comics yet. Grade one from the Scan tab.").foregroundStyle(Slab.muted)
            }
            ForEach(items) { item in
                NavigationLink(value: ScanRoute.result(item.submissionID)) { HistoryRow(item: item) }
            }
            if let next {
                Button("Show older comics") { Task { await load(cursor: next) } }
            }
        }
        .scrollContentBackground(.hidden)
        .readableColumn(700)
        .overlay { if !loaded && error == nil { ProgressView() } }
        .refreshable { await load(cursor: nil) }
        .task { if !loaded { await load(cursor: nil) } }
    }

    private func load(cursor: String?) async {
        do {
            let page = try await app.captureAPI.history(cursor: cursor)
            items = cursor == nil ? page.items : items + page.items
            next = page.nextCursor
            error = nil
        } catch { self.error = (error as? LocalizedError)?.errorDescription }
        loaded = true
    }
}

struct HistoryRow: View {
    let item: HistoryItem
    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(item.title?.isEmpty == false ? item.title! : "Unidentified comic").foregroundStyle(Slab.text)
                Text(HistoryWords.where(item)).font(.footnote).foregroundStyle(Slab.textSecondary)
            }
            Spacer()
            if let grade = item.grade { GradeBadge(grade: grade, short: nil).scaleEffect(0.7).frame(width: 60, height: 46) }
        }
    }
}

/// The collection, or its wantlist (the rows in the state "wishlist"), read whole from the server.
struct CollectionList: View {
    @EnvironmentObject private var app: AppModel
    @Environment(\.openURL) private var openURL
    let wanted: Bool
    @State private var rows: [CollectionItem]?
    @State private var error: String?

    var body: some View {
        List {
            if let error { Text(error).foregroundStyle(Slab.textSecondary) }
            if let rows {
                if rows.isEmpty {
                    Text(wanted ? "Nothing on your wantlist yet." : "Your collection is empty. A graded comic joins it after its audit.")
                        .foregroundStyle(Slab.muted)
                }
                ForEach(rows) { row in
                    if !wanted {
                        // The comic's own page: its market value, and its grading result when graded here.
                        NavigationLink { BookPage(item: row) } label: { CollectionRow(item: row) }
                    } else if let id = row.captureSubmissionID {
                        NavigationLink(value: ScanRoute.result(id)) { CollectionRow(item: row) }
                    } else {
                        CollectionRow(item: row)
                    }
                }
            }
            Section {
                Button(wanted ? "Add to your wantlist on the web" : "Edit your collection on the web") {
                    openURL(app.config.web.appendingPathComponent("collection"))
                }
            }
        }
        .scrollContentBackground(.hidden)
        .readableColumn(700)
        .overlay { if rows == nil && error == nil { ProgressView() } }
        .refreshable { await load() }
        .task(id: wanted) { await load() }
    }

    private func load() async {
        do {
            let snapshot = try await app.captureAPI.collection()
            rows = wanted ? snapshot.wanted : snapshot.owned
            error = nil
        } catch { self.error = (error as? LocalizedError)?.errorDescription }
    }
}

struct CollectionRow: View {
    let item: CollectionItem
    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(item.displayName).foregroundStyle(Slab.text)
                let detail = [item.publisher, item.year.map(String.init)].compactMap { $0 }.joined(separator: " · ")
                if !detail.isEmpty { Text(detail).font(.footnote).foregroundStyle(Slab.textSecondary) }
            }
            Spacer()
            if let grade = item.grade {
                GradeBadge(grade: String(format: "%.1f", grade), short: nil).scaleEffect(0.7).frame(width: 60, height: 46)
            } else if let previous = item.previousGrade {
                VStack(alignment: .trailing) {
                    Text("In review")
                    Text("Previous grade \(String(format: "%.1f", previous))").font(.footnote)
                }
            }
        }
    }
}
