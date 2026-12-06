#if canImport(UIKit)
import AVFoundation
import SwiftUI
import UIKit
import SuppliedPhotoCore

/// The app's own camera for one view (alpha plan M5.2). A fixed guide for the slot's archetype (a rectangle for
/// flat views, a trapezoid for angled ones, a centred gutter for the centerfold) and a manual shutter: nothing
/// moves with the picture and nothing is taken by itself (mobile/CLAUDE.md, capture archetypes). The photo is
/// the encoder's JPEG, kept byte for byte; a haptic confirms it was saved.
struct CameraCaptureView: View {
    let title: String
    let instruction: String
    let archetype: String
    let store: OriginalStore
    let completion: @MainActor (Result<OriginalPhoto?, Error>) -> Void
    @StateObject private var camera = CameraController()

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            CameraPreview(session: camera.session).ignoresSafeArea()
            VStack(spacing: 10) {
                Text(title).font(.headline).foregroundStyle(.white)
                Text(instruction).font(.callout).foregroundStyle(.white.opacity(0.9)).multilineTextAlignment(.center)
                if let problem = camera.problem {
                    Text(problem).font(.callout).foregroundStyle(.yellow).multilineTextAlignment(.center)
                        .accessibilityIdentifier("camera.problem")
                }
                // The fixed guide fills the space between the words and the shutter, never under the words.
                GuideShape(archetype: archetype)
                    .stroke(Color.white.opacity(0.9), style: StrokeStyle(lineWidth: 2, dash: [10, 6]))
                    .padding(.horizontal, 8).padding(.vertical, 6)
                    .allowsHitTesting(false)
                HStack {
                    Button("Cancel") { completion(.success(nil)) }.foregroundStyle(.white).frame(width: 90)
                    Spacer()
                    Button {
                        camera.capture { result in
                            switch result {
                            case .success(let (data, shutter)):
                                do {
                                    let photo = try store.importCameraJPEG(data, capturedAt: shutter)
                                    UINotificationFeedbackGenerator().notificationOccurred(.success)
                                    completion(.success(photo))
                                } catch { completion(.failure(error)) }
                            case .failure(let error): completion(.failure(error))
                            }
                        }
                    } label: {
                        Circle().fill(.white).frame(width: 72, height: 72)
                            .overlay(Circle().stroke(.black.opacity(0.3), lineWidth: 2).padding(4))
                    }
                    .disabled(!camera.ready || camera.busy)
                    .accessibilityLabel("Take photo")
                    Spacer()
                    Color.clear.frame(width: 90, height: 1)
                }
            }
            .padding(.horizontal, 20).padding(.vertical, 24)
        }
        .task { await camera.start() }
        .onDisappear { camera.stop() }
    }
}

/// The fixed guide for an archetype, in the space it is drawn in.
struct GuideShape: Shape {
    let archetype: String
    func path(in rect: CGRect) -> Path {
        var path = Path()
        let aspect: CGFloat = 0.66 // a comic cover is about 6.6 by 10
        var width = rect.width
        var height = width / aspect
        if height > rect.height { height = rect.height; width = height * aspect }
        let box = CGRect(x: rect.midX - width / 2, y: rect.midY - height / 2, width: width, height: height)
        switch archetype {
        case "angled":
            // Seen from the side: the far edge is shorter.
            let inset = box.width * 0.18
            path.move(to: CGPoint(x: box.minX + inset, y: box.minY))
            path.addLine(to: CGPoint(x: box.maxX - inset, y: box.minY))
            path.addLine(to: CGPoint(x: box.maxX, y: box.maxY))
            path.addLine(to: CGPoint(x: box.minX, y: box.maxY))
            path.closeSubpath()
        case "centerfold":
            path.addRect(box)
            path.move(to: CGPoint(x: box.midX, y: box.minY))
            path.addLine(to: CGPoint(x: box.midX, y: box.maxY))
        default:
            path.addRect(box)
            // The spine marker along the left edge.
            path.addRect(CGRect(x: box.minX, y: box.minY, width: 6, height: box.height))
        }
        return path
    }
}

enum CameraFailure: Error, LocalizedError {
    case notAllowed, unavailable, noPhoto
    var errorDescription: String? {
        switch self {
        case .notAllowed: return "GradeCast may not use the camera. Turn it on in Settings, or choose a photo instead."
        case .unavailable: return "This device has no camera GradeCast can use. Choose a photo instead."
        case .noPhoto: return "The photo was not taken. Try again."
        }
    }
}

@MainActor
final class CameraController: NSObject, ObservableObject, AVCapturePhotoCaptureDelegate {
    let session = AVCaptureSession()
    private let output = AVCapturePhotoOutput()
    private let queue = DispatchQueue(label: "gradecast.camera")
    @Published var ready = false
    @Published var busy = false
    @Published var problem: String?
    private var pending: ((Result<(Data, Date), Error>) -> Void)?
    private var shutter = Date()

    /// The system asks once, ever (iOS CLAUDE.md): here, in context, at the first capture.
    func start() async {
        // No camera (a simulator, or a device without one): say so before asking for a permission it cannot use.
        guard AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back) != nil else {
            problem = CameraFailure.unavailable.errorDescription; return
        }
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized: break
        case .notDetermined:
            guard await AVCaptureDevice.requestAccess(for: .video) else { problem = CameraFailure.notAllowed.errorDescription; return }
        default: problem = CameraFailure.notAllowed.errorDescription; return
        }
        guard let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back),
              let input = try? AVCaptureDeviceInput(device: device), session.canAddInput(input), session.canAddOutput(output)
        else { problem = CameraFailure.unavailable.errorDescription; return }
        session.beginConfiguration()
        session.sessionPreset = .photo
        session.addInput(input)
        session.addOutput(output)
        output.maxPhotoQualityPrioritization = .quality
        session.commitConfiguration()
        let session = self.session
        queue.async { session.startRunning() }
        ready = true
    }

    func stop() {
        let session = self.session
        queue.async { if session.isRunning { session.stopRunning() } }
    }

    func capture(_ done: @escaping (Result<(Data, Date), Error>) -> Void) {
        guard ready, !busy else { return }
        // JPEG, not the HEIC default: the server archives JPEG originals only.
        let settings = output.availablePhotoCodecTypes.contains(.jpeg)
            ? AVCapturePhotoSettings(format: [AVVideoCodecKey: AVVideoCodecType.jpeg]) : AVCapturePhotoSettings()
        settings.photoQualityPrioritization = .quality
        busy = true
        pending = done
        shutter = Date()
        output.capturePhoto(with: settings, delegate: self)
    }

    nonisolated func photoOutput(_ output: AVCapturePhotoOutput, didFinishProcessingPhoto photo: AVCapturePhoto, error: Error?) {
        let data = photo.fileDataRepresentation()
        Task { @MainActor in
            busy = false
            let done = pending
            pending = nil
            if let error { done?(.failure(error)); return }
            guard let data else { done?(.failure(CameraFailure.noPhoto)); return }
            done?(.success((data, shutter)))
        }
    }
}

struct CameraPreview: UIViewRepresentable {
    let session: AVCaptureSession
    func makeUIView(context: Context) -> PreviewView {
        let view = PreviewView()
        view.preview.session = session
        view.preview.videoGravity = .resizeAspectFill
        return view
    }
    func updateUIView(_ uiView: PreviewView, context: Context) {}

    final class PreviewView: UIView {
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
        var preview: AVCaptureVideoPreviewLayer { layer as! AVCaptureVideoPreviewLayer }
    }
}
#endif
