import GradeCastKit
import SwiftUI

/// Sign in, sign up with an invite code, and the two legal documents (alpha plan M5.1), as on Android.
struct SignedOutFlow: View {
    enum Screen: Hashable { case signUp, document(LegalDocument) }
    @EnvironmentObject private var app: AppModel
    @State private var path: [Screen] = []
    @State private var providers: AuthProviders = .none

    var body: some View {
        NavigationStack(path: $path) {
            SignInView(providers: $providers, onSignUp: { path.append(.signUp) })
                .navigationDestination(for: Screen.self) { screen in
                    switch screen {
                    case .signUp: SignUpView(providers: providers, onOpen: { path.append(.document($0)) },
                                             onDone: { path.removeAll() })
                    case .document(let document): LegalDocumentView(document: document)
                    }
                }
        }
        // An Apple or Google sign-in the server wants an invite code and the terms for (409 signup_required).
        .sheet(item: Binding(get: { app.providerSignUp }, set: { if $0 == nil { app.cancelProviderSignUp() } })) { prompt in
            ProviderSignUpSheet(prompt: prompt)
        }
    }
}

struct SignInView: View {
    @EnvironmentObject private var app: AppModel
    @Binding var providers: AuthProviders
    let onSignUp: () -> Void
    @State private var email = ""
    @State private var password = ""
    @State private var message: String?
    @State private var working = false
    @State private var support: String?

    private var busy: Bool { working || app.busy }
    private var hasEmail: Bool { !email.trimmingCharacters(in: .whitespaces).isEmpty }

    var body: some View {
        ScrollView {
            VStack(spacing: 14) {
                Text("Sign in to GradeCast").font(.title2.bold()).foregroundStyle(Slab.text)
                    .padding(.top, 48)
                TextField("Email", text: $email)
                    .textContentType(.username).keyboardType(.emailAddress)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                    .slabField().accessibilityIdentifier("signin.email")
                SecureField("Password", text: $password)
                    .textContentType(.password)
                    .slabField().accessibilityIdentifier("signin.password")
                    .onSubmit(signIn)
                Button(busy ? "Working..." : "Sign in", action: signIn)
                    .buttonStyle(PrimaryButtonStyle())
                    .disabled(!hasEmail || password.isEmpty || busy)
                    .accessibilityIdentifier("signin.submit")
                ProviderSignInButtons(providers: providers)
                if let shown = message ?? app.notice {
                    Text(shown).font(.callout).foregroundStyle(Slab.textSecondary)
                        .multilineTextAlignment(.center).accessibilityIdentifier("signin.message")
                }
                HStack(spacing: 16) {
                    Button("Forgot password?") { run { try await app.account.requestPasswordReset(email: email) } }
                    Button("Send the link again") { run { try await app.account.resendVerification(email: email) } }
                }
                .font(.callout).disabled(!hasEmail || busy)
                Button("Have an invite code? Create an account", action: onSignUp)
                    .font(.callout).disabled(busy)
                if let support {
                    Text("Help: \(support)").font(.footnote).foregroundStyle(Slab.muted)
                }
            }
            .padding(24)
            .readableColumn()
        }
        .background(Slab.page.ignoresSafeArea())
        .scrollDismissesKeyboard(.interactively)
        .task {
            let status = await app.account.status()
            support = status.supportEmail
            providers = status.providers
        }
    }

    private func signIn() {
        guard hasEmail, !password.isEmpty, !busy else { return }
        let secret = password
        password = ""
        message = nil
        Task { await app.signIn(email: email, password: secret) }
    }

    private func run(_ action: @escaping () async throws -> String) {
        working = true
        message = nil
        app.notice = nil
        Task {
            do { message = try await action() } catch { message = (error as? LocalizedError)?.errorDescription }
            working = false
        }
    }
}

/// Sign-up with an invite code, as on the web and Android: the code, an email, a password of 8 or more, and the
/// two documents in force accepted by their versions; training use is off unless turned on. Sign-up is not
/// open while the documents are drafts, and the live API answers 404 while sign-up is switched off.
struct SignUpView: View {
    @EnvironmentObject private var app: AppModel
    let providers: AuthProviders
    let onOpen: (LegalDocument) -> Void
    let onDone: () -> Void
    @State private var legal: LegalDocuments?
    @State private var loadError: String?
    @State private var code = ""
    @State private var email = ""
    @State private var password = ""
    @State private var accepted = false
    @State private var training = false
    @State private var busy = false
    @State private var created = false
    @State private var message: String?

    private var open: Bool { legal?.signUpOpen == true }
    private var complete: Bool {
        !code.trimmingCharacters(in: .whitespaces).isEmpty && !email.trimmingCharacters(in: .whitespaces).isEmpty
            && password.count >= 8 && accepted
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("Join GradeCast").font(.title2.bold()).foregroundStyle(Slab.text)
                if legal == nil && loadError == nil {
                    Text("Loading the terms...").foregroundStyle(Slab.muted)
                } else if let loadError {
                    Text(loadError).foregroundStyle(Slab.textSecondary)
                } else if !open {
                    Text("Sign-up is not open yet. The Terms of Use and the Privacy Notice are still being finished.")
                        .foregroundStyle(Slab.textSecondary).accessibilityIdentifier("signup.closed")
                }
                if created {
                    if let message { Text(message).foregroundStyle(Slab.text) }
                    Button("Back to sign in", action: onDone).buttonStyle(PrimaryButtonStyle())
                } else {
                    TextField("Invite code", text: $code)
                        .textInputAutocapitalization(.characters).autocorrectionDisabled().slabField()
                    TextField("Email", text: $email)
                        .textContentType(.username).keyboardType(.emailAddress)
                        .textInputAutocapitalization(.never).autocorrectionDisabled().slabField()
                    SecureField("Password (8 or more characters)", text: $password)
                        .textContentType(.newPassword).slabField()
                    ConsentFields(legal: legal, onOpen: onOpen, accepted: $accepted, training: $training)
                    Button(busy ? "Working..." : "Create account", action: create)
                        .buttonStyle(PrimaryButtonStyle())
                        .disabled(!open || !complete || busy)
                    if let message {
                        Text(message).font(.callout).foregroundStyle(Slab.textSecondary)
                            .accessibilityIdentifier("signup.message")
                    }
                    // Or with Apple or Google: the invite code and the terms above go with it when given.
                    ProviderSignInButtons(providers: providers, appleLabel: .signUp, signUp: providerSignUp)
                    if let notice = app.notice {
                        Text(notice).font(.callout).foregroundStyle(Slab.textSecondary)
                    }
                    Button("I already have an account", action: onDone).font(.callout).disabled(busy)
                }
            }
            .padding(24)
            .readableColumn()
        }
        .background(Slab.page.ignoresSafeArea())
        .navigationBarTitleDisplayMode(.inline)
        .task {
            guard legal == nil else { return }
            do { legal = try await app.account.legal() } catch { loadError = (error as? LocalizedError)?.errorDescription }
        }
    }

    private func providerSignUp() -> ProviderSignUp? {
        guard open, accepted, !code.trimmingCharacters(in: .whitespaces).isEmpty,
              let terms = legal?.document(named: "terms"), let privacy = legal?.document(named: "privacy") else { return nil }
        return ProviderSignUp(inviteCode: code, consent: SignUpConsent(termsVersion: terms.version,
                                                                       privacyVersion: privacy.version, trainingOptIn: training))
    }

    private func create() {
        guard let terms = legal?.document(named: "terms"), let privacy = legal?.document(named: "privacy") else { return }
        busy = true
        message = nil
        let secret = password
        Task {
            do {
                message = try await app.account.register(email: email, password: secret, code: code,
                    consent: SignUpConsent(termsVersion: terms.version, privacyVersion: privacy.version, trainingOptIn: training))
                created = true
                password = ""
            } catch {
                message = (error as? LocalizedError)?.errorDescription ?? "The account was not created."
            }
            busy = false
        }
    }
}

/// One legal document's text, as the server serves it.
struct LegalDocumentView: View {
    @EnvironmentObject private var app: AppModel
    let document: LegalDocument
    @State private var text: String?
    @State private var error: String?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text(document.title).font(.title2.bold()).foregroundStyle(Slab.text)
                if let error { Text(error).foregroundStyle(Slab.textSecondary) }
                else if let text {
                    ForEach(Array(LegalText.blocks(text).enumerated()), id: \.offset) { _, block in
                        switch block {
                        case .heading(let level, let words):
                            Text(words).font(level <= 1 ? .title3.bold() : .headline).padding(.top, 6)
                        case .paragraph(let words):
                            Text((try? AttributedString(markdown: words)) ?? AttributedString(words)).font(.callout)
                        case .item(let words):
                            Text("• ") + Text((try? AttributedString(markdown: words)) ?? AttributedString(words))
                        }
                    }
                    .foregroundStyle(Slab.text)
                    .textSelection(.enabled)
                }
                else { ProgressView() }
            }
            .padding(24)
            .frame(maxWidth: 700, alignment: .leading)
            .readableColumn(700)
        }
        .background(Slab.page.ignoresSafeArea())
        .task {
            do { text = try await app.account.legalDocument(document.name).text }
            catch { self.error = (error as? LocalizedError)?.errorDescription }
        }
    }
}
