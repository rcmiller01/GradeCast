import GradeCastKit
import SuppliedPhotoAccount
import SwiftUI

@main
struct GradeCastApp: App {
    @StateObject private var holder = AppHolder()

    var body: some Scene {
        WindowGroup {
            Group {
                if let app = holder.app {
                    RootView().environmentObject(app)
                } else {
                    StartupProblemView(message: holder.problem ?? "GradeCast could not start.")
                }
            }
            .tint(Slab.accent)
        }
    }
}

/// Builds the app's state once: the server from Info.plist, the Keychain-backed account session.
@MainActor
final class AppHolder: ObservableObject {
    let app: AppModel?
    let problem: String?

    init() {
        guard let config = ServerConfig.fromBundle() else {
            app = nil; problem = "This build has no server set (GradeCastServerBaseURL)."
            return
        }
        do {
            let origin = try AccountOrigin(config.api)
            let session = try AccountSession(origin: origin, vault: KeychainCredentialVault(origin: origin),
                                             transport: EphemeralAccountTransport(origin: origin))
            let owner = AccountOwner(clearLocalData: { LocalData.clear() })
            app = AppModel(config: config, session: session, http: URLSessionHTTPClient(), owner: owner)
            problem = nil
        } catch {
            app = nil
            problem = (error as? LocalizedError)?.errorDescription ?? "GradeCast could not start."
        }
    }
}

/// The phone's own files for the signed-in account: scans in progress and their photos.
enum LocalData {
    static var root: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("GradeCast", isDirectory: true)
    }

    static func clear() { try? FileManager.default.removeItem(at: root) }
}

struct RootView: View {
    @EnvironmentObject private var app: AppModel

    var body: some View {
        Group {
            switch app.phase {
            case .starting:
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity).background(Slab.page)
            case .signedOut:
                SignedOutFlow()
            case .signedIn:
                MainTabs()
            }
        }
        .task { if app.phase == .starting { await app.start() } }
    }
}

struct StartupProblemView: View {
    let message: String
    var body: some View {
        VStack(spacing: 12) {
            Text("GradeCast").font(.title.bold())
            Text(message).foregroundStyle(Slab.muted).multilineTextAlignment(.center)
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Slab.page)
    }
}
