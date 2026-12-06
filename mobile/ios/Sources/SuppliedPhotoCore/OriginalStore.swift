import CryptoKit
import Foundation
import ImageIO
import UniformTypeIdentifiers

public struct OriginalPhoto: Codable, Equatable, Sendable {
    public let id: UUID
    public let sha256: String
    public let byteSize: Int
    public let width: Int
    public let height: Int
    public let exifOrientation: Int?
    public let selectedAt: Date
    // Unknown remains unknown. This increment does not infer photographic time.
    public let capturedAt: Date?
    public let captureSource: String
}

/// Stores the bytes delivered by the picker, which may differ from Camera bytes
/// after provider privacy redaction. It never rotates or recompresses originals.
public struct OriginalStore: Sendable {
    public let directory: URL

    public init(directory: URL) throws {
        self.directory = directory
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    public func url(for photo: OriginalPhoto) -> URL {
        directory.appendingPathComponent(photo.id.uuidString).appendingPathExtension("jpg")
    }

    /// Invoke synchronously inside the provider's file-representation callback:
    /// its URL may stop existing as soon as that callback returns.
    public func importProviderFile(_ source: URL, selectedAt: Date = Date()) throws -> OriginalPhoto {
        let id = UUID()
        let destination = directory.appendingPathComponent(id.uuidString).appendingPathExtension("jpg")
        // copyItem does not decode/re-encode and never overwrites an existing file.
        try FileManager.default.copyItem(at: source, to: destination)
        return try keep(id: id, destination: destination, selectedAt: selectedAt, capturedAt: nil, source: "ios_photo_library")
    }

    /// A photo the app's own camera just took (alpha plan M5.2): the encoder's JPEG bytes, written once and never
    /// re-encoded, with the moment the shutter was pressed. Anything but a single JPEG is refused.
    public func importCameraJPEG(_ data: Data, capturedAt: Date, selectedAt: Date = Date()) throws -> OriginalPhoto {
        let id = UUID()
        let destination = directory.appendingPathComponent(id.uuidString).appendingPathExtension("jpg")
        try data.write(to: destination, options: .withoutOverwriting)
        return try keep(id: id, destination: destination, selectedAt: selectedAt, capturedAt: capturedAt, source: "ios_camera")
    }

    private func keep(id: UUID, destination: URL, selectedAt: Date, capturedAt: Date?, source: String) throws -> OriginalPhoto {
        do {
            try FileDurability.syncFile(destination)
            try FileDurability.syncDirectory(directory)
            let data = try Data(contentsOf: destination, options: .mappedIfSafe)
            guard let image = CGImageSourceCreateWithData(data as CFData, nil),
                  CGImageSourceGetType(image) as String? == UTType.jpeg.identifier,
                  CGImageSourceGetCount(image) == 1,
                  let properties = CGImageSourceCopyPropertiesAtIndex(image, 0, nil) as? [CFString: Any],
                  let width = properties[kCGImagePropertyPixelWidth] as? Int,
                  let height = properties[kCGImagePropertyPixelHeight] as? Int,
                  width > 0, height > 0,
                  CGImageSourceCreateImageAtIndex(image, 0, nil) != nil
            else { throw CaptureError.unsupportedImage }
            let orientation = properties[kCGImagePropertyOrientation] as? Int
            guard orientation.map({ (1...8).contains($0) }) ?? true
            else { throw CaptureError.unsupportedImage }
            let photo = OriginalPhoto(id: id, sha256: Self.hash(data), byteSize: data.count,
                width: width, height: height,
                exifOrientation: orientation,
                selectedAt: selectedAt, capturedAt: capturedAt, captureSource: source)
            let sidecar = destination.deletingPathExtension().appendingPathExtension("json")
            try JSONEncoder().encode(photo).write(to: sidecar, options: .atomic)
            try FileDurability.syncFile(sidecar)
            try FileDurability.syncDirectory(directory)
            return photo
        } catch {
            // Only this newly created, unassigned copy is removed. Provider and
            // accepted files are never modified by a rejected import.
            try? FileManager.default.removeItem(at: destination)
            try? FileManager.default.removeItem(at: destination.deletingPathExtension().appendingPathExtension("json"))
            throw error
        }
    }

    public func verify(_ photo: OriginalPhoto) throws {
        guard let data = try? Data(contentsOf: url(for: photo), options: .mappedIfSafe),
              data.count == photo.byteSize, Self.hash(data) == photo.sha256
        else { throw CaptureError.integrityMismatch }
    }

    static func hash(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }
}
