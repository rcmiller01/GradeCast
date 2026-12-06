import GradeCastKit
import SwiftUI

/// The signed-in app: Scan (capture, progress, results), Collection (History, the collection, the wantlist)
/// and Settings, as on Android (mobile/CLAUDE.md "Destinations"; Pulse is not in the alpha).
struct MainTabs: View {
    var body: some View {
        TabView {
            ScanHome()
                .tabItem { Label("Scan", systemImage: "camera") }
            CollectionHome()
                .tabItem { Label("Collection", systemImage: "books.vertical") }
            SettingsView()
                .tabItem { Label("Settings", systemImage: "gearshape") }
        }
    }
}
