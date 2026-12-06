# mobile/

The GradeCast phone apps. **All mobile files belong under this directory.**

```
mobile/
├── CLAUDE.md            shared constraints for both apps: read first
├── wire_contract_v1.md  the routes and fields the apps rely on (checked by a parity test)
├── android/             Kotlin app (Jetpack Compose); android/CLAUDE.md has its constraints
└── ios/                 Swift app (SwiftUI) and its Swift package; ios/CLAUDE.md has its constraints
```

Two separate native codebases against one shared backend, not a shared codebase with two shells. The
split is deliberate: verified in-app capture is what distinguishes a collector's scan from an uploaded
file, and that guarantee is only enforceable natively.

Grading always happens on the server. The apps capture photos, upload them, follow the job and show the
result; they never compute a grade, a severity or a deduction themselves.

**Shared with the web app, kept at the top of the repository:** `design-system/`, `DESIGN.md` and
`DESIGN.light.md` (the Slab Night tokens; the Android theme is generated from them and a parity test
fails if they drift). `impressable-pwa/` is the web app; nothing done here may change its behaviour.

**Tests.** Android: `cd mobile/android && bash ./gradlew testDebugUnitTest` (JDK 17 and the Android SDK;
no device needed). iOS: see `mobile/ios/README.md` (`swift test --package-path mobile/ios` for the
package, `xcodebuild` for the app).
