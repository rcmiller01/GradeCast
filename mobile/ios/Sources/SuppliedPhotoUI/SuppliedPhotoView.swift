#if canImport(UIKit)
import PhotosUI
import ImageIO
import SwiftUI
import UniformTypeIdentifiers
import SuppliedPhotoCore

@MainActor
public final class CaptureFeatureModel: ObservableObject {
    public let session: CaptureSession
    @Published public private(set) var snapshot: ScanSnapshot
    @Published var pickerRequest: SelectionRequest?
    @Published var cameraRequest: SelectionRequest?
    @Published var message: String?

    public init(session: CaptureSession) {
        self.session = session
        snapshot = session.snapshot
        // A provider request cannot survive process death. Preserve its original
        // accepted/review photos, but explicitly clear the abandoned request.
        if let request = snapshot.pendingSelection {
            do { try session.cancelSelection(request); snapshot = session.snapshot }
            catch { message = error.localizedDescription }
        }
    }

    func perform(_ action: () throws -> Void) {
        do { try action(); snapshot = session.snapshot; message = nil }
        catch { snapshot = session.snapshot; message = error.localizedDescription }
    }

    func beginSelection() {
        perform { pickerRequest = try session.beginSelection(for: snapshot.selectedSlotID) }
    }

    func beginCamera() {
        perform { cameraRequest = try session.beginSelection(for: snapshot.selectedSlotID) }
    }

    func finishCamera(_ result: Result<OriginalPhoto?, Error>, request: SelectionRequest) {
        finish(result, request: request)
        cameraRequest = nil
    }

    func finish(_ result: Result<OriginalPhoto?, Error>, request: SelectionRequest) {
        // A late result from a dismissed picker must not dismiss a newer picker.
        guard session.snapshot.pendingSelection == request else { return }
        perform {
            switch result {
            case .success(let photo):
                if let photo { try session.receive(photo, for: request) }
                else { try session.cancelSelection(request) }
            case .failure(let error):
                if session.snapshot.pendingSelection == request { try session.cancelSelection(request) }
                throw error
            }
        }
        // Duplicate/stale imports stay unassigned on disk for explicit recovery.
        if session.snapshot.pendingSelection == request {
            try? session.cancelSelection(request)
            snapshot = session.snapshot
        }
        pickerRequest = nil
    }

    func pickerDismissed() {
        if let request = session.snapshot.pendingSelection {
            perform { try session.cancelSelection(request) }
        }
        pickerRequest = nil
    }
}

/// Native selection/review surface. The host supplies a validated server plan.
/// With `camera` on, each view can also be taken with the app's own camera (alpha plan M5.2); the Camera
/// permission is then asked for in context, at the first shot. `extraLine` adds a host line under the served
/// guide (the upright guide). `ready` replaces the footer once every required view is accepted.
public struct SuppliedPhotoView<Ready: View>: View {
    @StateObject private var model: CaptureFeatureModel
    private let camera: Bool
    private let extraLine: (String) -> String?
    private let ready: () -> Ready

    public init(session: CaptureSession, camera: Bool = false, extraLine: @escaping (String) -> String? = { _ in nil },
                @ViewBuilder ready: @escaping () -> Ready) {
        _model = StateObject(wrappedValue: CaptureFeatureModel(session: session))
        self.camera = camera
        self.extraLine = extraLine
        self.ready = ready
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Review your photos").font(.title)
                Text("Use JPEG photos of the same physical comic. Older photos and photos without capture dates are welcome.")
                Picker("View", selection: Binding(get: { model.snapshot.selectedSlotID }, set: { slot in
                    model.perform { try model.session.selectSlot(slot) }
                })) {
                    ForEach(model.snapshot.plan.orderedSlots) { slot in
                        Text(slot.guide.title).tag(slot.id)
                    }
                }.pickerStyle(.menu)
                if let slot = model.snapshot.plan.slots.first(where: { $0.id == model.snapshot.selectedSlotID }) {
                    Text(slot.guide.title).font(.headline)
                    Text(slot.guide.body)
                    if let line = extraLine(slot.id) { Text(line).font(.callout.weight(.semibold)) }
                    if let tip = slot.guide.tip { Text(tip).font(.callout) }
                    if let photos = model.snapshot.photos[slot.id] {
                        if let photo = photos.review ?? photos.accepted {
                            OriginalPreview(url: model.session.originals.url(for: photo), label: slot.guide.title)
                                .id(photo.id)
                        }
                        if photos.review != nil {
                            HStack {
                                Button("Retake") { model.perform { try model.session.retake(slotID: slot.id) } }
                                    .buttonStyle(.bordered)
                                Button("Accept") { model.perform { try model.session.accept(slotID: slot.id) } }
                                    .buttonStyle(.borderedProminent)
                            }
                        } else {
                            if photos.accepted != nil {
                                Text("Accepted").font(.headline)
                                HStack {
                                    if camera { Button("Retake", action: model.beginCamera).buttonStyle(.bordered) }
                                    Button(camera ? "Choose another photo" : "Retake", action: model.beginSelection).buttonStyle(.bordered)
                                }
                            } else if camera {
                                Button("Take photo", action: model.beginCamera).buttonStyle(.borderedProminent)
                                    .accessibilityIdentifier("capture.camera")
                                Button("Choose a photo instead", action: model.beginSelection).buttonStyle(.bordered)
                                    .accessibilityIdentifier("capture.library")
                            } else {
                                Button("Select photo", action: model.beginSelection).buttonStyle(.borderedProminent)
                            }
                        }
                    }
                }
                if let message = model.message { Text(message).accessibilityIdentifier("captureError") }
                if model.snapshot.readyForSubmissionIntegration { ready() }
            }.padding()
        }
                .sheet(item: $model.pickerRequest, onDismiss: model.pickerDismissed) { request in
            OriginalPhotoPicker(store: model.session.originals) { result in
                model.finish(result, request: request)
            }
        }
        .fullScreenCover(item: $model.cameraRequest, onDismiss: model.pickerDismissed) { request in
            let slot = model.snapshot.plan.slots.first { $0.id == request.slotID }
            CameraCaptureView(title: slot?.guide.title ?? "", instruction: [slot?.guide.body, extraLine(request.slotID)]
                                .compactMap { $0 }.joined(separator: "\n"),
                              archetype: slot?.archetype ?? "flat", store: model.session.originals) { result in
                model.finishCamera(result, request: request)
            }
        }
    }
}

private struct OriginalPreview: View {
    let url: URL
    let label: String
    @State private var preview: UIImage?

    var body: some View {
        Group {
            if let preview {
                // Small enough that Retake and Accept stay on screen below it.
                Image(uiImage: preview).resizable().scaledToFit().frame(maxWidth: .infinity, maxHeight: 300)
                    .accessibilityLabel("Saved photo for \(label)")
            } else { ProgressView("Loading saved photo") }
        }
        .task(id: url) {
            preview = nil
            let image = await Task.detached(priority: .userInitiated) {
                guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
                      let thumbnail = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                        kCGImageSourceCreateThumbnailFromImageAlways: true,
                        kCGImageSourceCreateThumbnailWithTransform: true,
                        kCGImageSourceThumbnailMaxPixelSize: 1600,
                      ] as CFDictionary) else { return UIImage?.none }
                return UIImage(cgImage: thumbnail)
            }.value
            guard !Task.isCancelled else { return }
            preview = image
        }
    }
}

private struct OriginalPhotoPicker: UIViewControllerRepresentable {
    let store: OriginalStore
    let completion: @MainActor (Result<OriginalPhoto?, Error>) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(store: store, completion: completion) }
    func makeUIViewController(context: Context) -> PHPickerViewController {
        var config = PHPickerConfiguration()
        config.filter = .images
        config.selectionLimit = 1
        // Request the current representation, not an automatic JPEG conversion.
        config.preferredAssetRepresentationMode = .current
        let picker = PHPickerViewController(configuration: config)
        picker.delegate = context.coordinator
        return picker
    }
    func updateUIViewController(_ uiViewController: PHPickerViewController, context: Context) {}

    final class Coordinator: NSObject, PHPickerViewControllerDelegate {
        let store: OriginalStore
        let completion: @MainActor (Result<OriginalPhoto?, Error>) -> Void
        init(store: OriginalStore, completion: @escaping @MainActor (Result<OriginalPhoto?, Error>) -> Void) {
            self.store = store
            self.completion = completion
        }

        func picker(_ picker: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
            let completion = self.completion
            guard let result = results.first else {
                Task { @MainActor in completion(.success(nil)) }
                return
            }
            let selectedAt = Date()
            let store = self.store
            result.itemProvider.loadFileRepresentation(forTypeIdentifier: UTType.image.identifier) { url, error in
                let imported: Result<OriginalPhoto?, Error>
                do {
                    if let error { throw error }
                    guard let url else { throw CaptureError.unsupportedImage }
                    // Preserve before returning from this temporary-URL callback.
                    imported = .success(try store.importProviderFile(url, selectedAt: selectedAt))
                } catch { imported = .failure(error) }
                Task { @MainActor in completion(imported) }
            }
        }
    }
}
#endif
