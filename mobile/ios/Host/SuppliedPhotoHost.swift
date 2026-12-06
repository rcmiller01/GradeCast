import SwiftUI
import UniformTypeIdentifiers
import SuppliedPhotoCore
import SuppliedPhotoUI

/// Local integration host: import a saved server plan response as JSON, then
/// exercise the native picker/review. No server URL, login, or upload is wired.
@main
struct SuppliedPhotoHost: App {
    var body: some Scene { WindowGroup { HostRoot() } }
}

struct HostRoot: View {
    @State private var session: CaptureSession?
    @State private var importingPlan = false
    @State private var message: String?
    private var directory: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("SuppliedPhotoPreview", isDirectory: true)
    }

    var body: some View {
        Group {
            if let session {
                SuppliedPhotoView(session: session) {
                    Text("Required photos accepted. Upload integration is not available in this preview.")
                }
            }
            else {
                VStack(spacing: 16) {
                    Text("Photo review preview").font(.title)
                    Text("Open a saved slot-plan JSON response to start. This preview keeps photos on this device and cannot submit an assessment.")
                    Button("Open served plan JSON") { importingPlan = true }.buttonStyle(.borderedProminent)
                    if let message { Text(message) }
                }.padding().tint(.teal)
            }
        }
        .task {
            if FileManager.default.fileExists(atPath: directory.appendingPathComponent("scan.json").path) {
                do { session = try CaptureSession(directory: directory) }
                catch { message = error.localizedDescription }
            }
        }
        .fileImporter(isPresented: $importingPlan, allowedContentTypes: [.json]) { result in
            do {
                let url = try result.get()
                let scoped = url.startAccessingSecurityScopedResource()
                defer { if scoped { url.stopAccessingSecurityScopedResource() } }
                let plan = try JSONDecoder().decode(ServedPlan.self, from: Data(contentsOf: url))
                session = try CaptureSession(directory: directory, plan: plan)
            } catch { message = error.localizedDescription }
        }
    }
}
