// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "SuppliedPhotoCapture",
    platforms: [.iOS(.v16), .macOS(.v13)],
    products: [
        .library(name: "SuppliedPhotoCore", targets: ["SuppliedPhotoCore"]),
        .library(name: "SuppliedPhotoUI", targets: ["SuppliedPhotoUI"]),
        .library(name: "SuppliedPhotoUpload", targets: ["SuppliedPhotoUpload"]),
        .library(name: "SuppliedPhotoAccount", targets: ["SuppliedPhotoAccount"]),
        .library(name: "GradeCastKit", targets: ["GradeCastKit"]),
    ],
    targets: [
        .target(name: "SuppliedPhotoCore"),
        .target(name: "SuppliedPhotoUI", dependencies: ["SuppliedPhotoCore"]),
        .target(name: "SuppliedPhotoUpload", dependencies: ["SuppliedPhotoCore"], exclude: ["README.md"]),
        .target(name: "SuppliedPhotoAccount", exclude: ["README.md"]),
        // The iPhone app's logic (alpha plan M5): server calls, account state and the lists. The app target
        // in App/GradeCast.xcodeproj holds only the SwiftUI screens.
        .target(name: "GradeCastKit", dependencies: ["SuppliedPhotoAccount", "SuppliedPhotoCore", "SuppliedPhotoUpload"]),
        .testTarget(name: "GradeCastKitTests", dependencies: ["GradeCastKit", "SuppliedPhotoAccount", "SuppliedPhotoUpload"]),
        .testTarget(name: "SuppliedPhotoCoreTests", dependencies: ["SuppliedPhotoCore"]),
        .testTarget(name: "SuppliedPhotoUploadTests", dependencies: ["SuppliedPhotoUpload", "SuppliedPhotoCore"]),
        .testTarget(name: "SuppliedPhotoAccountTests", dependencies: ["SuppliedPhotoAccount"]),
    ]
)
