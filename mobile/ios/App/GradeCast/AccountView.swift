import GradeCastKit
import SwiftUI

/// Settings: the account (alpha plan M5.1). Sign out, sign out everywhere, and deleting the account in the app,
/// which Apple requires. Links to the web for model-key setup and report a problem (decision 10, M5.7).
struct SettingsView: View {
    @EnvironmentObject private var app: AppModel
    @State private var confirmEverywhere = false
    @State private var deleting = false

    var body: some View {
        NavigationStack {
            List {
                Section("Account") {
                    LabeledContent("Signed in as", value: app.email ?? "this account")
                    Button("Sign out") { Task { await app.signOut() } }
                        .disabled(app.busy).accessibilityIdentifier("settings.signout")
                    Button("Sign out on every device") { confirmEverywhere = true }
                        .disabled(app.busy)
                }
                Section {
                    Link("Your own model key (on the web)", destination: app.config.web.appendingPathComponent("settings"))
                    Link("Report a problem (on the web)", destination: app.config.web.appendingPathComponent("settings"))
                } header: { Text("On the web") }
                Section {
                    Button("Delete account", role: .destructive) { deleting = true }
                        .disabled(app.busy).accessibilityIdentifier("settings.delete")
                } footer: {
                    Text("Deletes your account and everything in it: photos, graded comics, your collection and wantlist. It cannot be undone.")
                }
                if let error = app.accountError {
                    Section { Text(error).foregroundStyle(Slab.danger) }
                }
            }
            .scrollContentBackground(.hidden)
            .readableColumn(700)
            .background(Slab.page.ignoresSafeArea())
            .navigationTitle("Settings")
            .confirmationDialog("Sign out on every device?", isPresented: $confirmEverywhere, titleVisibility: .visible) {
                Button("Sign out everywhere", role: .destructive) { Task { await app.signOutEverywhere() } }
            } message: {
                Text("Every sign-in of this account ends, this phone's included.")
            }
            .sheet(isPresented: $deleting) { DeleteAccountSheet() }
            .onAppear { app.accountError = nil }
        }
    }
}

/// Deletion asks for the password, as on the web and Android. A wrong password keeps the account and the sign-in.
/// An account made with Apple or Google has no password: it types DELETE instead (App Store guideline 5.1.1(v)).
struct DeleteAccountSheet: View {
    @EnvironmentObject private var app: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var password = ""
    @State private var typed = ""
    @State private var understood = false

    private var proofMissing: Bool { app.hasPassword ? password.isEmpty : typed.isEmpty }

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 16) {
                Text("Your account, its photos, graded comics, collection and wantlist are deleted from GradeCast and from this phone. This cannot be undone.")
                    .foregroundStyle(Slab.text)
                if app.hasPassword {
                    SecureField("Your password", text: $password)
                        .textContentType(.password).slabField().accessibilityIdentifier("delete.password")
                } else {
                    Text("Your account has no password. Type DELETE to confirm.").foregroundStyle(Slab.text)
                    TextField("DELETE", text: $typed)
                        .textInputAutocapitalization(.characters).autocorrectionDisabled()
                        .slabField().accessibilityIdentifier("delete.confirm")
                }
                Toggle("I understand this cannot be undone.", isOn: $understood).foregroundStyle(Slab.text)
                if let error = app.accountError {
                    Text(error).foregroundStyle(Slab.danger).accessibilityIdentifier("delete.error")
                }
                Button(role: .destructive) {
                    if app.hasPassword {
                        let secret = password
                        password = ""
                        Task { if await app.deleteAccount(password: secret) { dismiss() } }
                    } else {
                        let confirm = typed.trimmingCharacters(in: .whitespacesAndNewlines)
                        Task { if await app.deleteAccount(confirm: confirm) { dismiss() } }
                    }
                } label: {
                    Text(app.busy ? "Deleting..." : "Delete my account")
                        .font(.headline).frame(maxWidth: .infinity, minHeight: 48)
                        .foregroundStyle(.white).background(Slab.danger.opacity(proofMissing || !understood ? 0.35 : 1))
                        .clipShape(RoundedRectangle(cornerRadius: 10))
                }
                .disabled(proofMissing || !understood || app.busy)
                .accessibilityIdentifier("delete.submit")
                Spacer()
            }
            .padding(24)
            .readableColumn()
            .background(Slab.page.ignoresSafeArea())
            .navigationTitle("Delete account")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
            .onAppear { app.accountError = nil }
            .task { await app.loadAccountDetails() }
        }
    }
}
