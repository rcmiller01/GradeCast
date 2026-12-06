import AuthenticationServices
import GradeCastKit
import SwiftUI
import UIKit

/// "Sign in with Apple" and "Continue with Google" (M5b, mobile/wire_contract_v1.md, "Routes the Android app calls"), each shown
/// only while GET /api/auth/status says it is on. Apple is native; Google goes through the web app's hand-off page.
/// `signUp` gives the invite code and the terms when the screen already has them (the create-account screen).
struct ProviderSignInButtons: View {
    @EnvironmentObject private var app: AppModel
    @Environment(\.colorScheme) private var colorScheme
    let providers: AuthProviders
    var appleLabel: SignInWithAppleButton.Label = .signIn
    var signUp: () -> ProviderSignUp? = { nil }
    @State private var rawNonce = ""
    @State private var handoff = GoogleHandoff()
    @State private var message: String?

    var body: some View {
        if providers.appleEnabled || providers.googleEnabled {
            VStack(spacing: 10) {
                if providers.appleEnabled {
                    SignInWithAppleButton(appleLabel, onRequest: { request in
                        let nonce = ProviderSignIn.randomNonce()
                        rawNonce = nonce
                        message = nil
                        request.requestedScopes = [.fullName, .email]
                        request.nonce = ProviderSignIn.sha256Hex(nonce)
                    }, onCompletion: apple)
                    .signInWithAppleButtonStyle(colorScheme == .dark ? .white : .black)
                    .frame(maxWidth: .infinity, minHeight: 48, maxHeight: 48)
                    .clipShape(RoundedRectangle(cornerRadius: 10))
                    .id(colorScheme) // the button's style is fixed once drawn; redraw it when the theme changes
                    .disabled(app.busy)
                    .accessibilityIdentifier("signin.apple")
                }
                if providers.googleEnabled {
                    Button(action: google) {
                        Text("Continue with Google")
                            .font(.headline).frame(maxWidth: .infinity, minHeight: 48)
                            .foregroundStyle(Slab.text).background(Slab.surface)
                            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Slab.border))
                            .clipShape(RoundedRectangle(cornerRadius: 10))
                    }
                    .buttonStyle(.plain)
                    .disabled(app.busy)
                    .accessibilityIdentifier("signin.google")
                }
                if let message {
                    Text(message).font(.callout).foregroundStyle(Slab.textSecondary).multilineTextAlignment(.center)
                }
            }
        }
    }

    private func apple(_ result: Result<ASAuthorization, Error>) {
        switch result {
        case .success(let authorization):
            guard let apple = authorization.credential as? ASAuthorizationAppleIDCredential,
                  let credential = ProviderSignIn.appleCredential(identityToken: apple.identityToken, authorizationCode: apple.authorizationCode, rawNonce: rawNonce,
                                                                  fullName: apple.fullName)
            else { message = "Sign in with Apple did not give a sign-in. Try again."; return }
            let details = signUp()
            Task { await app.signIn(with: credential, signUp: details) }
        case .failure(let error):
            if (error as? ASAuthorizationError)?.code == .canceled { return }
            message = "Sign in with Apple did not finish. Try again."
        }
    }

    private func google() {
        message = nil
        let verifier = ProviderSignIn.randomVerifier()
        let url = ProviderSignIn.handoffURL(web: app.config.web, provider: "google",
                                            challenge: ProviderSignIn.challenge(for: verifier))
        handoff.start(url) { outcome in
            switch outcome {
            case .code(let code):
                let details = signUp()
                Task { await app.signIn(with: .google(code: code, verifier: verifier), signUp: details) }
            case .cancelled:
                break
            case .failed:
                message = "Sign-in with Google did not finish. Try again."
            }
        }
    }
}

/// The browser hand-off: ASWebAuthenticationSession opens the web app's hand-off page and returns on
/// `com.comicgrader.gradecast://signin?code=...`. It shares Safari's cookies (not ephemeral) so a passed
/// Cloudflare Access check and a Google sign-in carry over.
@MainActor
final class GoogleHandoff: NSObject, ASWebAuthenticationPresentationContextProviding {
    enum Outcome { case code(String), cancelled, failed }
    private var session: ASWebAuthenticationSession?

    func start(_ url: URL, done: @escaping @MainActor (Outcome) -> Void) {
        session?.cancel()
        let session = ASWebAuthenticationSession(url: url, callbackURLScheme: ProviderSignIn.callbackScheme) { [weak self] callback, error in
            Task { @MainActor in
                self?.session = nil
                if let error = error as? ASWebAuthenticationSessionError, error.code == .canceledLogin {
                    done(.cancelled)
                } else if let callback, let code = ProviderSignIn.code(fromCallback: callback) {
                    done(.code(code))
                } else {
                    done(.failed)
                }
            }
        }
        session.presentationContextProvider = self
        session.prefersEphemeralWebBrowserSession = false
        self.session = session
        if !session.start() { self.session = nil; done(.failed) }
    }

    nonisolated func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        MainActor.assumeIsolated {
            let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
            return scenes.flatMap(\.windows).first(where: \.isKeyWindow) ?? scenes.first.map { UIWindow(windowScene: $0) } ?? UIWindow()
        }
    }
}

/// The two legal documents and the two choices, as the create-account screen asks them; also used by the
/// provider sign-up step.
struct ConsentFields: View {
    let legal: LegalDocuments?
    let onOpen: (LegalDocument) -> Void
    @Binding var accepted: Bool
    @Binding var training: Bool

    var body: some View {
        if let legal {
            ForEach(legal.documents) { document in
                Button("Read the \(document.title)") { onOpen(document) }.font(.callout)
            }
        }
        Toggle("I have read and accept the Terms of Use and the Privacy Notice.", isOn: $accepted)
            .font(.callout).foregroundStyle(Slab.text)
        Toggle("Optional: let my photos and audit corrections be used to improve the detectors. You can change this later.",
               isOn: $training)
            .font(.callout).foregroundStyle(Slab.text)
    }
}

/// The server wants an invite code and the terms before it creates an account for this Apple or Google sign-in
/// (409 `signup_required`). The same sign-in is sent again with them.
struct ProviderSignUpSheet: View {
    @EnvironmentObject private var app: AppModel
    let prompt: ProviderSignUpPrompt
    @State private var path: [LegalDocument] = []
    @State private var legal: LegalDocuments?
    @State private var loadError: String?
    @State private var code = ""
    @State private var accepted = false
    @State private var training = false

    private var open: Bool { legal?.signUpOpen == true }
    private var complete: Bool { !code.trimmingCharacters(in: .whitespaces).isEmpty && accepted }

    var body: some View {
        NavigationStack(path: $path) {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Text("Join GradeCast").font(.title2.bold()).foregroundStyle(Slab.text)
                    Text(prompt.message).foregroundStyle(Slab.textSecondary)
                    if let email = prompt.email {
                        LabeledContent("\(prompt.providerName) account", value: email).font(.callout).foregroundStyle(Slab.text)
                    }
                    if legal == nil && loadError == nil {
                        Text("Loading the terms...").foregroundStyle(Slab.muted)
                    } else if let loadError {
                        Text(loadError).foregroundStyle(Slab.textSecondary)
                    } else if !open {
                        Text("Sign-up is not open yet. The Terms of Use and the Privacy Notice are still being finished.")
                            .foregroundStyle(Slab.textSecondary)
                    }
                    TextField("Invite code", text: $code)
                        .textInputAutocapitalization(.characters).autocorrectionDisabled().slabField()
                        .accessibilityIdentifier("provider-signup.code")
                    ConsentFields(legal: legal, onOpen: { path.append($0) }, accepted: $accepted, training: $training)
                    Button(app.busy ? "Working..." : "Create account", action: create)
                        .buttonStyle(PrimaryButtonStyle())
                        .disabled(!open || !complete || app.busy)
                        .accessibilityIdentifier("provider-signup.submit")
                    if let error = prompt.error {
                        Text(error).font(.callout).foregroundStyle(Slab.textSecondary)
                            .accessibilityIdentifier("provider-signup.message")
                    }
                }
                .padding(24)
                .readableColumn()
            }
            .background(Slab.page.ignoresSafeArea())
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { app.cancelProviderSignUp() } } }
            .navigationDestination(for: LegalDocument.self) { LegalDocumentView(document: $0) }
            .task {
                guard legal == nil else { return }
                do { legal = try await app.account.legal() } catch { loadError = (error as? LocalizedError)?.errorDescription }
            }
        }
        .interactiveDismissDisabled(app.busy)
    }

    private func create() {
        guard let terms = legal?.document(named: "terms"), let privacy = legal?.document(named: "privacy") else { return }
        let details = ProviderSignUp(inviteCode: code, consent: SignUpConsent(termsVersion: terms.version,
                                                                               privacyVersion: privacy.version, trainingOptIn: training))
        Task { await app.completeProviderSignUp(details) }
    }
}
