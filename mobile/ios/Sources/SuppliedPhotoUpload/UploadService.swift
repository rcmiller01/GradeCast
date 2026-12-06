import Foundation
import SuppliedPhotoCore

public enum UploadServiceFailure: String, Error, Sendable {
    case invalidRegistry, alreadyOwned, closed, accountTransition, accountRequired, unknownSession
}

/// Immutable non-secret locator. upload.json is the sole authoritative job state.
public struct UploadRegistration: Codable, Equatable, Sendable {
    public let sessionIdentifier: String
    public let accountID: String
    public let scanID: UUID
    public let origin: URL
    public let scanRelativeDirectory: String
    public let uploadRelativeDirectory: String
}

public struct UploadServiceContext: Sendable {
    public let registration: UploadRegistration
    public let scanDirectory: URL
    public let uploadDirectory: URL
    public let origin: UploadOrigin
}

public protocol RegistryUploadTransport: UploadTransport {
    var sessionIdentifier: String { get }
    func handleBackgroundEvents(completion: @escaping @Sendable () -> Void)
}
extension BackgroundFileTransport: RegistryUploadTransport {}

/// Factory must preserve BackgroundFileTransport's attempt validation (method,
/// body filename/hash/root binding) and cancel/invalidation completion contract.
/// Service independently validates identity/origin and both application journals.
public typealias RegistryTransportFactory = @Sendable (UploadServiceContext) throws -> any RegistryUploadTransport
public typealias RegistryAuthorizationFactory = @Sendable (String) -> AuthorizationProvider
public typealias RejectedBackgroundSessionHandler = @Sendable (String) async -> Void

private struct RegistryFile: Codable {
    let schemaVersion: Int
    let entries: [UploadRegistration]
}

/// Application-lifetime owner, independent of SwiftUI views. Construction and
/// registration never acquire credentials. The host must explicitly select its
/// account via switchAccount before restore/resume, and use this same switch
/// barrier before changing AccountSession (even when signing back into the same
/// subject). Pending transport cancellation must resolve its send continuations;
/// switching waits for old coordinator journal writes to finish.
///
/// The injected rejection handler cancels an unknown/wrong-owner OS session
/// without credentials. The service then completes that callback once/on main.
/// Valid callbacks are forwarded before coordinator resume; the transport owns
/// the delegate-drain/processing-checkpoint barrier and retains every callback.
///
/// Ordinary launch resumes only prepared/transferring journals. Durable attention
/// and known jobs do not automatically retry. Explicit resume may reconcile an
/// attention state under the same identifiers; known failed jobs stay failed.
/// This service does not solve secure background refresh, TLS redirect/coalescing
/// acceptance, finite execution budgets or physical-device lifecycle acceptance.
/// It is not instantiated by the preview Host.
public actor UploadService {
    private let root: URL
    private let origin: UploadOrigin
    private let registryURL: URL
    private let ownership: RegistryOwnership
    private let transportFactory: RegistryTransportFactory
    private let authorizationFactory: RegistryAuthorizationFactory
    private let rejectSession: RejectedBackgroundSessionHandler
    private var registrations: [String: UploadRegistration]
    private var runtimes: [String: Runtime] = [:]
    // An attached OS session can outlive any one run. Keep application ownership
    // until explicit switch/shutdown retires it, even if a view drops its handle.
    private var runtimeLifetime: UploadService?
    private var activeAccount: String?
    private var generation: UInt64 = 0
    private var transitionTail: Task<Void, Error>?
    private var transitions = 0
    private var closed = false

    private struct Runtime {
        let transport: any RegistryUploadTransport
        let processing: ServiceProcessingTransport
        let coordinator: UploadCoordinator
        var run: (id: UUID, task: Task<UploadState, Error>, started: ProcessingStart)?
    }

    public init(containerRoot: URL, trustedOrigin: UploadOrigin,
                transportFactory: @escaping RegistryTransportFactory,
                authorizationFactory: @escaping RegistryAuthorizationFactory,
                rejectBackgroundSession: @escaping RejectedBackgroundSessionHandler) throws {
        guard containerRoot.isFileURL else { throw UploadServiceFailure.invalidRegistry }
        let root = containerRoot.standardizedFileURL.resolvingSymlinksInPath()
        let ownership = try RegistryOwnership(root.path)
        let url = root.appendingPathComponent("upload-registry.json")
        var entries: [UploadRegistration] = []
        if FileManager.default.fileExists(atPath: url.path) {
            try Self.safeFile(url, root: root)
            let file = try UploadDisk.read(RegistryFile.self, from: url)
            guard file.schemaVersion == 1 else { throw UploadServiceFailure.invalidRegistry }
            entries = file.entries
        }
        guard Set(entries.map(\.sessionIdentifier)).count == entries.count,
              Set(entries.map(\.scanRelativeDirectory)).count == entries.count,
              Set(entries.map(\.uploadRelativeDirectory)).count == entries.count
        else { throw UploadServiceFailure.invalidRegistry }
        for entry in entries { try Self.validateLocator(entry, root: root, origin: trustedOrigin) }
        try Self.validateDistinctDirectories(entries, root: root)
        self.root = root; self.origin = trustedOrigin; self.registryURL = url; self.ownership = ownership
        self.transportFactory = transportFactory; self.authorizationFactory = authorizationFactory
        self.rejectSession = rejectBackgroundSession
        self.registrations = Dictionary(uniqueKeysWithValues: entries.map { ($0.sessionIdentifier, $0) })
    }

    public func registeredSessions() throws -> [UploadRegistration] {
        try requireOpen()
        return registrations.values.sorted { $0.sessionIdentifier < $1.sessionIdentifier }
    }

    /// Register only an already prepared, explicitly acknowledged upload. No new
    /// scan, plan, originals, submission or grade is manufactured here.
    @discardableResult
    public func registerPreparedScan(accountID: String, scanRelativeDirectory: String,
                                     uploadRelativeDirectory: String) throws -> UploadRegistration {
        try requireAccount(accountID)
        let upload = try Self.relative(uploadRelativeDirectory, root: root)
        try Self.safeFile(upload.appendingPathComponent("upload.json"), root: root)
        let state = try UploadDisk.read(UploadState.self, from: upload.appendingPathComponent("upload.json"))
        guard state.accountID == accountID else { throw UploadFailure.accountChanged }
        let entry = UploadRegistration(sessionIdentifier: BackgroundFileTransport.identifier(accountID: accountID, scanID: state.scanID),
            accountID: accountID, scanID: state.scanID, origin: origin.baseURL,
            scanRelativeDirectory: scanRelativeDirectory, uploadRelativeDirectory: uploadRelativeDirectory)
        _ = try validateJournals(entry)
        if let existing = registrations[entry.sessionIdentifier] {
            guard existing == entry else { throw UploadServiceFailure.invalidRegistry }
            return existing
        }
        guard !registrations.values.contains(where: {
            $0.scanRelativeDirectory == entry.scanRelativeDirectory || $0.uploadRelativeDirectory == entry.uploadRelativeDirectory
        }) else { throw UploadServiceFailure.invalidRegistry }
        var next = registrations; next[entry.sessionIdentifier] = entry
        try Self.validateDistinctDirectories(Array(next.values), root: root)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        try UploadDisk.write(RegistryFile(schemaVersion: 1, entries: next.values.sorted { $0.sessionIdentifier < $1.sessionIdentifier }), to: registryURL)
        registrations = next
        return entry
    }

    /// Serialized FIFO account changes. Even a same-subject switch cancels and
    /// drains old work before allowing a fresh transport with the stable ID.
    public func switchAccount(to subject: String?) async throws {
        try requireOpen()
        guard subject == nil || !(subject?.isEmpty ?? true) else { throw UploadServiceFailure.accountRequired }
        transitions += 1
        let previous = transitionTail
        let task = Task { [weak self] in
            _ = await previous?.result
            guard let self else { return }
            try await self.performSwitch(to: subject)
        }
        transitionTail = task
        defer { transitions -= 1 }
        try await task.value
    }

    private func performSwitch(to subject: String?) async throws {
        generation &+= 1
        activeAccount = nil
        let old = runtimes
        var firstError: Error?
        for runtime in old.values {
            do { try await runtime.coordinator.suspendForAccountChange() }
            catch { if firstError == nil { firstError = error } }
        }
        for runtime in old.values { _ = await runtime.run?.task.result }
        runtimes.removeAll()
        runtimeLifetime = nil
        if let firstError { throw firstError }
        activeAccount = subject
    }

    /// Reattach all owned sessions on app launch, before any view exists. Only
    /// still-pending work starts automatically; attention/terminal work is kept.
    @discardableResult
    public func restorePending() async throws -> [UploadRegistration] {
        try requireAccount(activeAccount)
        let entries = registrations.values.filter { $0.accountID == activeAccount }.sorted { $0.sessionIdentifier < $1.sessionIdentifier }
        for entry in entries {
            let state = try attach(entry)
            if state.jobID == nil && [.prepared, .transferring].contains(state.phase) { launch(entry.sessionIdentifier) }
        }
        return entries
    }

    /// Explicit user/application resume, not a retry timer. Concurrent resumes
    /// share one retained task and never create a duplicate transport.
    @discardableResult
    public func resume(sessionIdentifier: String) async throws -> UploadState {
        let entry = try ownedEntry(sessionIdentifier)
        _ = try attach(entry)
        return try await launch(sessionIdentifier).value
    }

    public func state(sessionIdentifier: String) async throws -> UploadState {
        let entry = try ownedEntry(sessionIdentifier)
        _ = try attach(entry)
        return await runtimes[sessionIdentifier]!.coordinator.state
    }

    /// Suitable for an eventual UIApplicationDelegate bridge. Completion is
    /// retained immediately and requires no view task or interactive login.
    public func handleBackgroundEvents(identifier: String, completion: @escaping @Sendable () -> Void) async {
        let once = EventCompletion(completion)
        do {
            let entry = try ownedEntry(identifier)
            let state = try attach(entry)
            let epoch = generation
            if runtimes[identifier]!.run == nil && state.jobID == nil && [.prepared, .transferring].contains(state.phase) {
                launch(identifier)
            }
            var runtime = runtimes[identifier]!
            // A queued run must first clear the transport's previous terminal
            // latch. Observe its one real processingBegan call; never restart
            // application debt merely for another callback on an active task.
            while let run = runtime.run {
                guard await run.started.wait() else { throw UploadServiceFailure.invalidRegistry }
                try requireAccount(entry.accountID)
                guard generation == epoch, let current = runtimes[identifier], current.coordinator === runtime.coordinator
                else { throw UploadFailure.accountChanged }
                if let next = current.run, next.id != run.id {
                    runtime = current // A successive explicit retry also needs its own start proof.
                    continue
                }
                break
            }
            try requireAccount(entry.accountID)
            guard generation == epoch, runtimes[identifier]?.coordinator === runtime.coordinator
            else { throw UploadFailure.accountChanged }
            let transport = runtimes[identifier]!.transport
            transport.handleBackgroundEvents(completion: { once.finish() })
            if runtime.run != nil {
                // An explicit retry can still be acquiring authority while its
                // disk journal says attention. Only that run may checkpoint
                // its wake after scheduling or durably settling processing.
                return
            } else {
                // Already durable attention/terminal truth: no fresh authority
                // or grading retry is needed merely to finish this event wake.
                await transport.processingCheckpoint()
            }
        } catch {
            await rejectSession(identifier)
            once.finish()
        }
    }

    public func shutdown() async throws {
        try requireOpen()
        guard transitions == 0 else { throw UploadServiceFailure.accountTransition }
        closed = true // Fence new calls before cancellation yields.
        defer { ownership.release() }
        try await performSwitch(to: nil)
    }

    private func requireOpen() throws { if closed { throw UploadServiceFailure.closed } }
    private func requireAccount(_ subject: String?) throws {
        try requireOpen()
        guard transitions == 0 else { throw UploadServiceFailure.accountTransition }
        guard let activeAccount, let subject else { throw UploadServiceFailure.accountRequired }
        guard activeAccount == subject else { throw UploadFailure.accountChanged }
    }
    private func ownedEntry(_ identifier: String) throws -> UploadRegistration {
        try requireAccount(activeAccount)
        guard let entry = registrations[identifier] else { throw UploadServiceFailure.unknownSession }
        guard entry.accountID == activeAccount else { throw UploadFailure.accountChanged }
        return entry
    }

    private func attach(_ entry: UploadRegistration) throws -> UploadState {
        // Synchronous validation/factory/installation cannot yield into an
        // account switch and install an old runtime after that switch finishes.
        let (scan, state, context) = try validateJournals(entry)
        if runtimes[entry.sessionIdentifier] != nil { return state }
        let transport = try transportFactory(context)
        guard transport.sessionIdentifier == entry.sessionIdentifier else { throw UploadServiceFailure.invalidRegistry }
        let processing = ServiceProcessingTransport(transport)
        let coordinator = try UploadCoordinator(directory: context.uploadDirectory, originals: scan.originals,
            accountID: entry.accountID, origin: origin, transport: processing, authorize: authorizationFactory(entry.accountID))
        runtimes[entry.sessionIdentifier] = Runtime(transport: transport, processing: processing, coordinator: coordinator)
        runtimeLifetime = self
        return state
    }
    @discardableResult
    private func launch(_ identifier: String) -> Task<UploadState, Error> {
        if let run = runtimes[identifier]!.run { return run.task }
        let coordinator = runtimes[identifier]!.coordinator
        let runID = UUID()
        let started = ProcessingStart()
        runtimes[identifier]!.processing.observeStart(started)
        // Retain application ownership while work exists, and settle before
        // Task.value resolves so an immediate explicit retry starts fresh.
        let task = Task { [self] in
            let result: Result<UploadState, Error>
            do { result = .success(try await coordinator.resume()) }
            catch { result = .failure(error) }
            await started.settled()
            finished(identifier, runID: runID)
            return try result.get()
        }
        runtimes[identifier]!.run = (runID,task,started)
        return task
    }
    private func finished(_ identifier: String, runID: UUID) {
        guard runtimes[identifier]?.run?.id == runID else { return }
        runtimes[identifier]?.run = nil
    }

    private func validateJournals(_ entry: UploadRegistration) throws -> (CaptureSession, UploadState, UploadServiceContext) {
        try Self.validateLocator(entry, root: root, origin: origin)
        let scanDirectory = try Self.relative(entry.scanRelativeDirectory, root: root)
        let uploadDirectory = try Self.relative(entry.uploadRelativeDirectory, root: root)
        let scanFile = scanDirectory.appendingPathComponent("scan.json")
        let uploadFile = uploadDirectory.appendingPathComponent("upload.json")
        try Self.safeFile(scanFile, root: root); try Self.safeFile(uploadFile, root: root)
        let snapshot = try UploadDisk.read(ScanSnapshot.self, from: scanFile)
        let originalDirectory = scanDirectory.appendingPathComponent("originals")
        guard FileManager.default.fileExists(atPath: originalDirectory.path), originalDirectory.resolvingSymlinksInPath() == originalDirectory
        else { throw UploadServiceFailure.invalidRegistry }
        let photos = snapshot.photos.values.flatMap { [$0.accepted,$0.review].compactMap { $0 } } + snapshot.retainedAttempts.map(\.photo)
        for photo in photos { try Self.safeFile(originalDirectory.appendingPathComponent(photo.id.uuidString + ".jpg"), root: root, maxBytes: 50 * 1024 * 1024) }
        let scan = try CaptureSession(directory: scanDirectory)
        let state = try UploadDisk.read(UploadState.self, from: uploadFile)
        guard state.schemaVersion == 1, snapshot.scanID == entry.scanID, state.scanID == entry.scanID, state.accountID == entry.accountID,
              snapshot.readyForSubmissionIntegration, state.sameComicAcknowledged,
              state.capturePlan == snapshot.plan.name, state.planVersion == snapshot.plan.version,
              state.requiredSlots == snapshot.plan.requiredSlots,
              Set(state.assets.map(\.slot)) == Set(snapshot.photos.filter { $0.value.accepted != nil }.keys),
              Set(state.assets.map(\.slot)).count == state.assets.count,
              state.assets.allSatisfy({ snapshot.photos[$0.slot]?.accepted == $0.photo && $0.selectedAtWire == UploadDisk.timestamp($0.photo.selectedAt)
                  && $0.capturedAtWire == $0.photo.capturedAt.map(UploadDisk.timestamp) })
        else { throw UploadServiceFailure.invalidRegistry }
        if state.phase == .queued || state.jobID != nil {
            guard let job = state.jobID, !job.isEmpty, let manifest = state.manifestSHA256,
                  manifest.count == 64, manifest.allSatisfy({ $0.isHexDigit }),
                  let serverState = state.serverSubmissionState, ["queued","audit_ready","failed","protected"].contains(serverState),
                  state.phase != .queued || serverState != "failed"
            else { throw UploadServiceFailure.invalidRegistry }
        }
        let transferFile = uploadDirectory.appendingPathComponent("background-transfers.json")
        if FileManager.default.fileExists(atPath: transferFile.path) {
            try Self.safeFile(transferFile, root: root)
            let transfer = try UploadDisk.read(TransferJournal.self, from: transferFile)
            guard transfer.accountID == entry.accountID, transfer.sessionIdentifier == entry.sessionIdentifier,
                  transfer.origin == origin.baseURL else { throw UploadServiceFailure.invalidRegistry }
            for attempt in transfer.attempts {
                guard attempt.accountID == entry.accountID, attempt.sessionIdentifier == entry.sessionIdentifier
                else { throw UploadServiceFailure.invalidRegistry }
                try origin.validate(attempt.url)
            }
        }
        return (scan, state, UploadServiceContext(registration: entry, scanDirectory: scanDirectory, uploadDirectory: uploadDirectory, origin: origin))
    }
    private static func validateLocator(_ entry: UploadRegistration, root: URL, origin: UploadOrigin) throws {
        guard !entry.accountID.isEmpty, entry.origin == origin.baseURL,
              entry.sessionIdentifier == BackgroundFileTransport.identifier(accountID: entry.accountID, scanID: entry.scanID)
        else { throw UploadServiceFailure.invalidRegistry }
        let scan = try relative(entry.scanRelativeDirectory, root: root)
        let upload = try relative(entry.uploadRelativeDirectory, root: root)
        guard scan != upload, !scan.path.hasPrefix(upload.path + "/"), !upload.path.hasPrefix(scan.path + "/")
        else { throw UploadServiceFailure.invalidRegistry }
    }
    private static func relative(_ path: String, root: URL) throws -> URL {
        let pieces = path.split(separator: "/", omittingEmptySubsequences: false)
        guard !pieces.isEmpty, pieces.allSatisfy({ !$0.isEmpty && $0 != "." && $0 != ".." && $0.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || "-_ .".contains($0)) } })
        else { throw UploadServiceFailure.invalidRegistry }
        let url = root.appendingPathComponent(path, isDirectory: true).standardizedFileURL
        guard url.resolvingSymlinksInPath() == url, url.path.hasPrefix(root.path + "/") else { throw UploadServiceFailure.invalidRegistry }
        return url
    }
    private static func validateDistinctDirectories(_ entries: [UploadRegistration], root: URL) throws {
        let paths = try entries.flatMap { [try relative($0.scanRelativeDirectory, root: root).path, try relative($0.uploadRelativeDirectory, root: root).path] }
        for (index, path) in paths.enumerated() {
            for other in paths.dropFirst(index + 1) {
                guard path != other, !path.hasPrefix(other + "/"), !other.hasPrefix(path + "/")
                else { throw UploadServiceFailure.invalidRegistry }
            }
        }
    }
    private static func safeFile(_ url: URL, root: URL, maxBytes: Int = 16 * 1024 * 1024) throws {
        guard url.resolvingSymlinksInPath() == url, url.path.hasPrefix(root.path + "/"),
              let values = try? url.resourceValues(forKeys: [.isRegularFileKey,.fileSizeKey]),
              values.isRegularFile == true, let size = values.fileSize, size <= maxBytes
        else { throw UploadServiceFailure.invalidRegistry }
    }
}

private final class EventCompletion: @unchecked Sendable {
    private let lock = NSLock()
    private var callback: (@Sendable () -> Void)?
    init(_ callback: @escaping @Sendable () -> Void) { self.callback = callback }
    func finish() {
        lock.lock(); let value = callback; callback = nil; lock.unlock()
        if let value { DispatchQueue.main.async(execute: value) }
    }
}

/// Prevent independent service instances from owning the same registry in this
/// process. The app container is already private to the host; no cross-process
/// or App Group sharing is claimed. shutdown releases ownership after draining.
private final class RegistryOwnership: @unchecked Sendable {
    private static let lock = NSLock()
    private static var held = Set<String>()
    private let key: String
    private var released = false
    init(_ key: String) throws {
        Self.lock.lock(); defer { Self.lock.unlock() }
        guard Self.held.insert(key).inserted else { throw UploadServiceFailure.alreadyOwned }
        self.key = key
    }
    func release() {
        Self.lock.lock(); defer { Self.lock.unlock() }
        if !released { Self.held.remove(key); released = true }
    }
    deinit { release() }
}

private actor ProcessingStart {
    private var began = false
    private var ended = false
    private var waiters: [CheckedContinuation<Bool,Never>] = []
    func signal() { began = true; let saved = waiters; waiters = []; saved.forEach { $0.resume(returning:true) } }
    func settled() {
        ended = true
        if !began { let saved = waiters; waiters = []; saved.forEach { $0.resume(returning:false) } }
    }
    func wait() async -> Bool {
        if began { return true }
        if ended { return false }
        return await withCheckedContinuation { waiters.append($0) }
    }
}

/// Observe, rather than duplicate, the coordinator's begin-processing call.
private final class ServiceProcessingTransport: UploadTransport, @unchecked Sendable {
    private let underlying: any RegistryUploadTransport
    private let lock = NSLock()
    private var nextStart: ProcessingStart?
    init(_ underlying: any RegistryUploadTransport) { self.underlying = underlying }
    func observeStart(_ start: ProcessingStart) { lock.lock(); nextStart = start; lock.unlock() }
    private func start() -> ProcessingStart? { lock.lock(); defer { lock.unlock() }; return nextStart }
    func processingBegan() async {
        let observed = start()
        await underlying.processingBegan()
        await observed?.signal()
    }
    func send(_ request: UploadRequest, bearer: String) async throws -> UploadResponse { try await underlying.send(request,bearer:bearer) }
    func cancelForAccountChange() async { await underlying.cancelForAccountChange() }
    func processingCheckpoint() async { await underlying.processingCheckpoint() }
}
