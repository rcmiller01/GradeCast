import GradeCastKit
import SuppliedPhotoCore
import SuppliedPhotoUI
import SuppliedPhotoUpload
import SwiftUI

/// The Scan tab (alpha plan M5.2-5.4): choose a served plan, photograph each view, send it, follow the
/// grading, open the result.
struct ScanHome: View {
    @EnvironmentObject private var app: AppModel
    @StateObject private var holder = ScanStoreHolder()

    var body: some View {
        Group {
            if let store = holder.store { ScanRoot(store: store) } else { ProgressView() }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Slab.page.ignoresSafeArea())
        .task(id: app.subject) {
            if let subject = app.subject { holder.open(app: app, subject: subject) }
        }
    }
}

@MainActor
final class ScanStoreHolder: ObservableObject {
    @Published var store: ScanStore?
    func open(app: AppModel, subject: String) {
        if store == nil { store = ScanStore(app: app, subject: subject) }
    }
}

enum ScanRoute: Hashable { case job(String), result(String) }

struct ScanRoot: View {
    @EnvironmentObject private var app: AppModel
    @ObservedObject var store: ScanStore
    @State private var path: [ScanRoute] = []

    var body: some View {
        NavigationStack(path: $path) {
            Group {
                if let session = store.current {
                    CaptureScreen(store: store, session: session) { scanID in
                        if let job = store.sent.first(where: { $0.scanID == scanID })?.state.jobID { path.append(.job(job)) }
                    }
                } else {
                    StartScan(store: store, open: { path.append($0) })
                }
            }
            .navigationDestination(for: ScanRoute.self) { route in
                switch route {
                case .job(let id): JobProgressView(jobID: id, open: { path.append($0) })
                case .result(let id): ResultView(submissionID: id)
                }
            }
        }
    }
}

/// Choosing what to photograph, and the scans this phone sent.
struct StartScan: View {
    @EnvironmentObject private var app: AppModel
    @ObservedObject var store: ScanStore
    let open: (ScanRoute) -> Void
    @State private var plans: [ServedPlan]?
    @State private var error: String?

    var body: some View {
        List {
            Section {
                if let plans {
                    if plans.isEmpty { Text("No capture plan is open right now. Try again later.").foregroundStyle(Slab.muted) }
                    ForEach(plans, id: \.name) { plan in
                        Button { store.start(plan: plan) } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("\(plan.slots.count) photos").font(.headline).foregroundStyle(Slab.text)
                                Text(plan.orderedSlots.map(\.guide.title).joined(separator: " · "))
                                    .font(.footnote).foregroundStyle(Slab.textSecondary)
                                // The served name, so two plans with the same views can be told apart.
                                Text(plan.name).font(.caption2.monospaced()).foregroundStyle(Slab.muted)
                            }
                            .padding(.vertical, 4)
                        }
                        .accessibilityIdentifier("plan.\(plan.name)")
                    }
                } else if let error {
                    Text(error).foregroundStyle(Slab.textSecondary)
                    Button("Try again") { Task { await loadPlans() } }
                } else {
                    ProgressView()
                }
            } header: { Text("Grade a comic") } footer: {
                Text("Photograph one comic, every view the plan asks for. Photos stay on this phone until they are sent.")
            }
            if !store.sent.isEmpty {
                Section("Sent from this phone") {
                    ForEach(store.sent) { entry in SentRow(store: store, entry: entry, open: open) }
                }
            }
            if let message = store.message {
                Section { Text(message).foregroundStyle(Slab.danger) }
            }
        }
        .scrollContentBackground(.hidden)
        .readableColumn(700)
        .navigationTitle("Scan")
        .refreshable { await loadPlans(); store.reloadSent() }
        .task {
            if plans == nil { await loadPlans() }
            await store.resumeUnsent()
        }
    }

    private func loadPlans() async {
        do { plans = try await app.captureAPI.offeredPlans(); error = nil }
        catch { self.error = (error as? LocalizedError)?.errorDescription }
    }
}

struct SentRow: View {
    @ObservedObject var store: ScanStore
    let entry: ScanStore.Sent
    let open: (ScanRoute) -> Void

    var body: some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text("Comic").foregroundStyle(Slab.text)
                Text(status).font(.footnote).foregroundStyle(Slab.textSecondary)
            }
            Spacer()
            if let job = entry.state.jobID {
                Button("Open") { open(.job(job)) }
            } else if store.sending.contains(entry.scanID) {
                ProgressView()
            } else {
                Button("Try again") { Task { await store.resume(entry.scanID) } }
            }
        }
    }

    private var status: String {
        if entry.state.jobID != nil { return "Sent" }
        if store.sending.contains(entry.scanID) { return "Sending..." }
        if entry.state.phase == .needsAttention { return ScanStore.words(entry.state.attention) }
        return "Waiting to send"
    }
}

/// One comic being photographed: the existing review screen with the camera, then the same-comic check and Send.
struct CaptureScreen: View {
    @ObservedObject var store: ScanStore
    let session: CaptureSession
    let sent: (UUID) -> Void
    @State private var sameComic = false
    @State private var sending = false
    @State private var confirmDiscard = false

    var body: some View {
        capture.readableColumn(700).background(Slab.page.ignoresSafeArea())
    }

    private var capture: some View {
        SuppliedPhotoView(session: session, camera: true, extraLine: UprightGuide.line(slotID:)) {
            VStack(alignment: .leading, spacing: 12) {
                Toggle("Every photo is of this one comic.", isOn: $sameComic).foregroundStyle(Slab.text)
                Button(sending ? "Sending..." : "Send for grading") {
                    sending = true
                    Task {
                        if let id = await store.send(sameComic: sameComic) { sent(id) }
                        sending = false
                    }
                }
                .buttonStyle(PrimaryButtonStyle())
                .disabled(!sameComic || sending)
                .accessibilityIdentifier("capture.send")
                if let message = store.message { Text(message).font(.callout).foregroundStyle(Slab.danger) }
            }
            .padding(.top, 8)
        }
        .id(session.snapshot.scanID)
        .background(Slab.page.ignoresSafeArea())
        .toolbar(.hidden, for: .tabBar)   // Retake and Accept must never sit under it; Put aside is the way out
        .navigationTitle("Photograph your comic")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .cancellationAction) { Button("Put aside") { confirmDiscard = true } }
        }
        .confirmationDialog("Put this scan aside?", isPresented: $confirmDiscard, titleVisibility: .visible) {
            Button("Put aside", role: .destructive) { store.discardCurrent() }
        } message: {
            Text("Its photos stay on this phone, but this scan will not be sent. You can start a new one.")
        }
    }
}

/// Job progress (GET /capture-submissions/jobs/{id}), checked while the screen is open; the phase words are the
/// server's. When the job is done, its result opens.
struct JobProgressView: View {
    @EnvironmentObject private var app: AppModel
    let jobID: String
    let open: (ScanRoute) -> Void
    @State private var job: JobStatus?
    @State private var error: String?
    @State private var opened = false

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Your comic is being assessed").font(.title2.bold()).foregroundStyle(Slab.text)
            if let job {
                ProgressView(value: min(max(job.progress, 0), 1))
                if let message = job.shownMessage { Text(message).foregroundStyle(Slab.textSecondary) }
                if job.status == "failed" {
                    Text(job.failure?.message ?? "This comic could not be assessed. Your originals are saved.")
                        .foregroundStyle(Slab.danger)
                }
                if let id = job.submissionID, job.finished {
                    Button("See where it stands") { open(.result(id)) }.buttonStyle(PrimaryButtonStyle())
                }
            } else if let error {
                Text(error).foregroundStyle(Slab.textSecondary)
            } else {
                ProgressView()
            }
            Text("You can leave this screen. Your comic is in History under Collection, and its audit waits for you there.")
                .font(.footnote).foregroundStyle(Slab.muted)
            Spacer()
        }
        .padding(24)
        .readableColumn()
        .background(Slab.page.ignoresSafeArea())
        .navigationBarTitleDisplayMode(.inline)
        .task {
            // Poll while the screen is open (mobile/CLAUDE.md: poll in the foreground, push in the background).
            while !Task.isCancelled {
                do {
                    let next = try await app.captureAPI.job(jobID)
                    job = next; error = nil
                    if next.finished {
                        if let id = next.submissionID, !opened, next.status == "complete" { opened = true; open(.result(id)) }
                        return
                    }
                } catch { self.error = (error as? LocalizedError)?.errorDescription }
                try? await Task.sleep(for: .seconds(5))
            }
        }
    }
}
