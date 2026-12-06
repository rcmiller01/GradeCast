import Foundation

enum TransferKind: String, Codable { case upload, download }
struct TransferBinding: Codable, Equatable {
    let taskID: Int
    let operationID: String
    let accountID: String
    let sessionIdentifier: String
    let url: URL
    let method: String
    var kind: TransferKind = .upload
    let bodyFilename: String?
    let bodyRootFingerprint: String?
    let bodySHA256: String?
    let createdAt: String
    var terminalStatus: Int?
    var terminalReason: String?

    enum CodingKeys: String, CodingKey {
        case taskID, operationID, accountID, sessionIdentifier, url, method, kind
        case bodyFilename, bodyRootFingerprint, bodySHA256, createdAt, terminalStatus, terminalReason
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        taskID = try c.decode(Int.self, forKey: .taskID); operationID = try c.decode(String.self, forKey: .operationID)
        accountID = try c.decode(String.self, forKey: .accountID); sessionIdentifier = try c.decode(String.self, forKey: .sessionIdentifier)
        url = try c.decode(URL.self, forKey: .url); method = try c.decode(String.self, forKey: .method)
        kind = try c.decodeIfPresent(TransferKind.self, forKey: .kind) ?? .upload
        bodyFilename = try c.decodeIfPresent(String.self, forKey: .bodyFilename)
        bodyRootFingerprint = try c.decodeIfPresent(String.self, forKey: .bodyRootFingerprint)
        bodySHA256 = try c.decodeIfPresent(String.self, forKey: .bodySHA256)
        createdAt = try c.decode(String.self, forKey: .createdAt)
        terminalStatus = try c.decodeIfPresent(Int.self, forKey: .terminalStatus)
        terminalReason = try c.decodeIfPresent(String.self, forKey: .terminalReason)
    }
    init(taskID: Int, operationID: String, accountID: String, sessionIdentifier: String,
         url: URL, method: String, kind: TransferKind, bodyFilename: String?,
         bodyRootFingerprint: String?, bodySHA256: String?, createdAt: String) {
        self.taskID = taskID; self.operationID = operationID; self.accountID = accountID
        self.sessionIdentifier = sessionIdentifier; self.url = url; self.method = method; self.kind = kind
        self.bodyFilename = bodyFilename; self.bodyRootFingerprint = bodyRootFingerprint
        self.bodySHA256 = bodySHA256; self.createdAt = createdAt
    }
    func validate(origin: UploadOrigin) throws {
        try origin.validate(url)
        guard !operationID.isEmpty, taskID > 0 else { throw UploadFailure.invalidJournal }
        if kind == .download {
            guard method == "GET", bodyFilename == nil, bodyRootFingerprint == nil, bodySHA256 == nil
            else { throw UploadFailure.invalidJournal }
        } else {
            guard ["POST", "PUT"].contains(method), let file = bodyFilename, !file.isEmpty,
                  file != ".", file != "..", !file.contains("/"), !file.contains("\\"),
                  let root = bodyRootFingerprint, root.count == 64, root.allSatisfy(\.isHexDigit),
                  let hash = bodySHA256, hash.count == 64, hash.allSatisfy(\.isHexDigit)
            else { throw UploadFailure.invalidJournal }
        }
    }
}
struct TransferJournal: Codable {
    let accountID: String
    let sessionIdentifier: String
    let origin: URL
    var attempts: [TransferBinding]
    var refusedTaskIDs: [Int]? = nil
}

/// Invoked only under the transport lock. Durable scheduling checkpoints differ
/// from terminal checkpoints: completion of the successor creates fresh debt.
struct BackgroundEventBarrier {
    private var handlers: [@Sendable () -> Void] = []
    private var eventsDrained = false
    private var pendingResults = Set<Int>()
    private var terminalCheckpoint = false
    private var processingInProgress = false
    mutating func register(_ handler: @escaping @Sendable () -> Void, outstandingOSWork: Bool) {
        // No OS wake identifier exists in this API. A live task conservatively
        // requires a fresh drain; late callbacks with no live work use the last drain.
        if outstandingOSWork { eventsDrained = false }
        handlers.append(handler)
    }
    mutating func beginEvents() { eventsDrained = false }
    mutating func finishEvents() { eventsDrained = true }
    mutating func beginSend() { terminalCheckpoint = false; processingInProgress = true }
    mutating func response(taskID: Int, ordinal: Int?, liveSuccessorOrdinal: Int?) {
        guard !terminalCheckpoint else { return }
        if let ordinal, let successor = liveSuccessorOrdinal, successor > ordinal { return }
        pendingResults.insert(taskID)
    }
    mutating func recordResponse(taskID: Int, ordinal: Int?, liveSuccessorOrdinal: Int?, durableMarker: () throws -> Void) throws {
        do { try durableMarker() }
        catch { response(taskID: taskID, ordinal: ordinal, liveSuccessorOrdinal: nil); throw error }
        response(taskID: taskID, ordinal: ordinal, liveSuccessorOrdinal: liveSuccessorOrdinal)
    }
    mutating func scheduledNextTask() { pendingResults.removeAll(); processingInProgress = false }
    mutating func committedTerminalState() { pendingResults.removeAll(); processingInProgress = false; terminalCheckpoint = true }
    mutating func takeReady() -> [@Sendable () -> Void] {
        guard eventsDrained, pendingResults.isEmpty, !processingInProgress else { return [] }
        let ready = handlers; handlers.removeAll(); return ready
    }
}

/// Registration precedes invalidation dispatch; late/repeated callers observe
/// the same completion and never create a second session retirement.
struct BackgroundSessionRetirement {
    private var started = false
    private(set) var finished = false
    private var waiters: [CheckedContinuation<Void, Never>] = []
    mutating func register(_ waiter: CheckedContinuation<Void, Never>) -> Bool {
        if finished { waiter.resume(); return false }
        waiters.append(waiter)
        guard !started else { return false }
        started = true; return true
    }
    mutating func complete() -> [CheckedContinuation<Void, Never>] {
        finished = true
        let result = waiters; waiters.removeAll(); return result
    }
}

enum BackgroundDownloadBody {
    static let limit = 2 * 1024 * 1024
    /// URLSession deletes its temporary download after the delegate returns.
    /// Read bounded bytes synchronously, keeping responses in memory only.
    static func consume(_ location: URL, status: Int?) throws -> Data {
        guard let status else { throw UploadFailure.invalidResponse }
        // URL resource values may be cached across callbacks; consult the file
        // system afresh, including for rejected HTTP response bodies.
        let values = try FileManager.default.attributesOfItem(atPath: location.path)
        guard values[.type] as? FileAttributeType == .typeRegular,
              let size = (values[.size] as? NSNumber)?.intValue, size <= limit else { throw UploadFailure.invalidResponse }
        // The coordinator only needs the status of a rejected response.
        guard (200..<300).contains(status) else { return Data() }
        let input = try FileHandle(forReadingFrom: location); defer { try? input.close() }
        let data = try input.read(upToCount: limit + 1) ?? Data()
        guard data.count <= limit, data.count == size else { throw UploadFailure.invalidResponse }
        return data
    }
}
/// Additional TLS challenge restriction, not a per-request redirect boundary.
/// System trust evaluation still decides whether an allowed peer is trusted.
struct UploadServerTrustPolicy {
    private let scheme: String?
    private let host: String?
    private let port: Int

    init(origin: URL) {
        scheme = origin.scheme?.lowercased()
        host = origin.host?.lowercased()
        port = origin.port ?? 443
    }

    func disposition(for space: URLProtectionSpace, suspended: Bool) -> URLSession.AuthChallengeDisposition {
        guard !suspended, scheme == "https", !space.isProxy(),
              space.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              space.protocol?.lowercased() == "https",
              let host, space.host.lowercased() == host,
              (1...65535).contains(port), space.port == port else {
            return .cancelAuthenticationChallenge
        }
        // Never manufacture a trust credential or relax normal validation.
        return .performDefaultHandling
    }
}

/// OS-managed uploads and readbacks. The host retains one instance per stable
/// identifier and checkpoints coordinator processing after durable state commits.
public final class BackgroundFileTransport: NSObject, UploadTransport, URLSessionDataDelegate, URLSessionDownloadDelegate, @unchecked Sendable {
    public let sessionIdentifier: String
    private let accountID: String
    private let origin: UploadOrigin
    private let trustPolicy: UploadServerTrustPolicy
    private let journalURL: URL
    private let bodyDirectory: URL
    private let lock = NSLock()
    private var journal: TransferJournal
    private var waiters: [Int: CheckedContinuation<UploadResponse, Error>] = [:]
    private var buffers: [Int: Data] = [:]
    private var bodyFailures: [Int: UploadFailure] = [:]
    private var liveTasks: [Int: URLSessionTask] = [:] // Unknown after restoration until validated enumeration.
    private var barrier = BackgroundEventBarrier()
    private var generation = 0
    private var suspended = false
    private var sessionStorage: URLSession?
    private var retirement = BackgroundSessionRetirement()

    private func background() -> URLSession? { lock.withLock {
        guard !retirement.finished else { return nil }
        if let existing = sessionStorage { return existing }
        let configuration = URLSessionConfiguration.background(withIdentifier: sessionIdentifier)
        configuration.isDiscretionary = false; configuration.waitsForConnectivity = true
        configuration.httpCookieStorage = nil; configuration.urlCredentialStorage = nil
        configuration.urlCache = nil
        #if os(iOS)
        configuration.sessionSendsLaunchEvents = true
        #endif
        let queue = OperationQueue(); queue.maxConcurrentOperationCount = 1
        let value = URLSession(configuration: configuration, delegate: self, delegateQueue: queue)
        sessionStorage = value; return value
    } }
    public static func identifier(accountID: String, scanID: UUID) -> String {
        "com.comicgrader.suppliedphoto." + UploadDisk.hash(Data(accountID.utf8)).prefix(24) + "." + scanID.uuidString.lowercased()
    }
    public init(directory: URL, accountID: String, scanID: UUID, origin: UploadOrigin) throws {
        self.accountID = accountID; self.origin = origin
        bodyDirectory = directory.standardizedFileURL.resolvingSymlinksInPath()
        let identifier = Self.identifier(accountID: accountID, scanID: scanID); sessionIdentifier = identifier
        journalURL = directory.appendingPathComponent("background-transfers.json")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        if FileManager.default.fileExists(atPath: journalURL.path) {
            journal = try UploadDisk.read(TransferJournal.self, from: journalURL)
            guard journal.accountID == accountID, journal.sessionIdentifier == identifier,
                  journal.origin == origin.baseURL,
                  journal.attempts.allSatisfy({ $0.accountID == accountID && $0.sessionIdentifier == identifier })
            else { throw UploadFailure.accountChanged }
            guard journal.attempts.count <= 128, (journal.refusedTaskIDs?.count ?? 0) <= 128 else { throw UploadFailure.invalidJournal }
            for binding in journal.attempts { try binding.validate(origin: origin) }
        } else {
            journal = TransferJournal(accountID: accountID, sessionIdentifier: identifier, origin: origin.baseURL, attempts: [])
            try UploadDisk.write(journal, to: journalURL)
        }
        trustPolicy = UploadServerTrustPolicy(origin: journal.origin)
        super.init()
    }
    private func persist(_ next: TransferJournal) throws { try UploadDisk.write(next, to: journalURL); journal = next }
    private func dispatchReadyLocked() {
        for callback in barrier.takeReady() { DispatchQueue.main.async(execute: callback) }
    }
    public func processingBegan() async {
        lock.withLock { barrier.beginSend() }
    }
    public func processingCheckpoint() async {
        lock.withLock { barrier.committedTerminalState(); dispatchReadyLocked() }
    }
    /// Call for the matching identifier only. Every callback is retained exactly
    /// once. Unknown restored tasks cannot prove a durable successor checkpoint.
    public func handleBackgroundEvents(completion: @escaping @Sendable () -> Void) {
        lock.withLock {
            let outstanding = !retirement.finished && journal.attempts.contains { $0.terminalReason == nil }
            barrier.register(completion, outstandingOSWork: outstanding); dispatchReadyLocked()
        }
        _ = background()
    }
    public func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        guard session.configuration.identifier == sessionIdentifier else { return }
        lock.withLock { barrier.finishEvents(); dispatchReadyLocked() }
    }
    public func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                           completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        lock.withLock {
            barrier.beginEvents()
            completionHandler(trustPolicy.disposition(for: challenge.protectionSpace, suspended: suspended), nil)
        }
    }
    public func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                           newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        // Background sessions do not invoke this redirect callback. TLS policy
        // and final-origin detection retain their separately documented limits.
        completionHandler(nil)
    }
    private func tasks() async -> [URLSessionTask] {
        guard let system = background() else { return [] }
        return await withCheckedContinuation { c in system.getAllTasks { c.resume(returning: $0) } }
    }
    private func binding(for task: URLSessionTask) -> TransferBinding? {
        guard let binding = journal.attempts.last(where: { $0.taskID == task.taskIdentifier }),
              binding.operationID == task.taskDescription, binding.url == task.originalRequest?.url,
              binding.method == task.originalRequest?.httpMethod,
              (binding.kind == .download && task is URLSessionDownloadTask) ||
                (binding.kind == .upload && task is URLSessionUploadTask)
        else { return nil }
        return binding
    }
    private func refuse(_ id: Int) throws {
        var next = journal; var refused = next.refusedTaskIDs ?? []
        if !refused.contains(id) { refused.append(id) }
        next.refusedTaskIDs = Array(refused.suffix(128))
        if let index = next.attempts.lastIndex(where: { $0.taskID == id }), next.attempts[index].terminalReason == nil {
            next.attempts[index].terminalReason = "ownership_refused"
        }
        try persist(next)
    }
    private func liveSuccessorOrdinal() -> Int? {
        liveTasks = liveTasks.filter { $0.value.state == .running && binding(for: $0.value) != nil }
        return liveTasks.keys.compactMap { id in journal.attempts.lastIndex(where: { $0.taskID == id }) }.max()
    }
    public func send(_ request: UploadRequest, bearer: String) async throws -> UploadResponse {
        try origin.validate(request.url)
        let epoch = try lock.withLock {
            guard !suspended else { throw UploadFailure.accountChanged }
            barrier.beginSend(); return generation
        }
        guard !bearer.isEmpty, !bearer.contains("\r"), !bearer.contains("\n") else { throw UploadFailure.authenticationRequired }
        var wire = URLRequest(url: request.url); wire.httpMethod = request.method
        wire.cachePolicy = .reloadIgnoringLocalCacheData
        wire.setValue("Bearer " + bearer, forHTTPHeaderField: "Authorization"); wire.setValue("application/json", forHTTPHeaderField: "Accept")
        let kind: TransferKind
        let file: URL?; let hash: String?; let rootFingerprint: String?
        if request.method == "GET" {
            guard request.bodyFile == nil, request.contentType == nil else { throw UploadFailure.incompleteInput }
            kind = .download; file = nil; hash = nil; rootFingerprint = nil
        } else {
            guard ["POST", "PUT"].contains(request.method), let body = request.bodyFile,
                  let type = request.contentType else { throw UploadFailure.incompleteInput }
            kind = .upload; file = body.standardizedFileURL.resolvingSymlinksInPath()
            guard file?.deletingLastPathComponent().path == bodyDirectory.path else { throw UploadFailure.invalidJournal }
            hash = try UploadDisk.hashFile(file!); rootFingerprint = UploadDisk.hash(Data(bodyDirectory.path.utf8))
            wire.setValue(type, forHTTPHeaderField: "Content-Type")
        }
        guard let system = background() else { throw UploadFailure.accountChanged }
        let active = await tasks()
        try lock.withLock {
            guard !suspended, generation == epoch else { throw UploadFailure.accountChanged }
            liveTasks.removeAll()
            for task in active {
                if binding(for: task) == nil { task.cancel(); try refuse(task.taskIdentifier) }
                else if task.state == .running { liveTasks[task.taskIdentifier] = task }
            }
        }
        return try await withCheckedThrowingContinuation { continuation in
            do {
                try lock.withLock {
                    guard !suspended, generation == epoch else { throw UploadFailure.accountChanged }
                    if let task = active.first(where: { $0.taskDescription == request.operationID && $0.state != .completed && $0.state != .canceling }) {
                        guard let old = binding(for: task), old.kind == kind, old.bodySHA256 == hash,
                              old.bodyFilename == file?.lastPathComponent, old.url == request.url,
                              old.method == request.method, waiters[task.taskIdentifier] == nil else { throw UploadFailure.invalidJournal }
                        guard old.bodyRootFingerprint == rootFingerprint else { task.cancel(); throw UploadFailure.networkInterrupted }
                        waiters[task.taskIdentifier] = continuation
                        if buffers[task.taskIdentifier] == nil, kind == .upload { buffers[task.taskIdentifier] = Data() }
                        task.resume(); liveTasks[task.taskIdentifier] = task
                        barrier.scheduledNextTask(); dispatchReadyLocked(); return
                    }
                    guard journal.attempts.count < 128 else { throw UploadFailure.invalidJournal }
                    let task: URLSessionTask = kind == .download ? system.downloadTask(with: wire) : system.uploadTask(with: wire, fromFile: file!)
                    task.taskDescription = request.operationID
                    let binding = TransferBinding(taskID: task.taskIdentifier, operationID: request.operationID,
                        accountID: accountID, sessionIdentifier: sessionIdentifier, url: request.url, method: request.method,
                        kind: kind, bodyFilename: file?.lastPathComponent, bodyRootFingerprint: rootFingerprint,
                        bodySHA256: hash, createdAt: UploadDisk.timestamp(Date()))
                    var next = journal; next.attempts.append(binding)
                    do { try persist(next) } catch { task.cancel(); throw error }
                    waiters[task.taskIdentifier] = continuation
                    if kind == .upload { buffers[task.taskIdentifier] = Data() }
                    task.resume(); liveTasks[task.taskIdentifier] = task
                    // Releases prior result processing only after the next task
                    // is durably bound AND resumed, not after its eventual result.
                    barrier.scheduledNextTask(); dispatchReadyLocked()
                }
            } catch { continuation.resume(throwing: error) }
        }
    }
    public func cancelForAccountChange() async {
        lock.withLock {
            generation += 1; suspended = true; liveTasks.removeAll()
            var next = journal
            for index in next.attempts.indices where next.attempts[index].terminalReason == nil { next.attempts[index].terminalReason = "account_changed" }
            try? persist(next) // Revoke and cancel even if the journal is unwritable.
        }
        // Attach even a restored, never-instantiated OS session before retiring
        // it. Repeated calls after invalidation must not instantiate it again.
        guard let system = background() else { return }
        await withCheckedContinuation { continuation in
            let shouldStart = lock.withLock { retirement.register(continuation) }
            if shouldStart { system.invalidateAndCancel() }
        }
    }
    public func urlSession(_ session: URLSession, didBecomeInvalidWithError error: Error?) {
        guard session.configuration.identifier == sessionIdentifier else { return }
        let pending: ([CheckedContinuation<Void, Never>], [CheckedContinuation<UploadResponse, Error>]) = lock.withLock {
            suspended = true; sessionStorage = nil; liveTasks.removeAll()
            for id in waiters.keys {
                barrier.response(taskID: id, ordinal: journal.attempts.lastIndex(where: { $0.taskID == id }), liveSuccessorOrdinal: nil)
            }
            let abandoned = Array(waiters.values); waiters.removeAll(); buffers.removeAll(); bodyFailures.removeAll()
            // Invalidation is a delegate drain, not a durable coordinator commit.
            barrier.finishEvents(); dispatchReadyLocked()
            return (retirement.complete(), abandoned)
        }
        pending.1.forEach { $0.resume(throwing: UploadFailure.accountChanged) }
        pending.0.forEach { $0.resume() }
    }
    public func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard session.configuration.identifier == sessionIdentifier else { return }
        lock.withLock {
            barrier.beginEvents()
            guard binding(for: dataTask)?.kind == .upload else { dataTask.cancel(); return }
            let current = buffers[dataTask.taskIdentifier] ?? Data()
            if current.count + data.count > BackgroundDownloadBody.limit {
                bodyFailures[dataTask.taskIdentifier] = .invalidResponse; dataTask.cancel(); return
            }
            buffers[dataTask.taskIdentifier] = current + data
        }
    }
    public func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask,
                           didWriteData bytesWritten: Int64, totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        guard session.configuration.identifier == sessionIdentifier else { return }
        lock.withLock {
            barrier.beginEvents()
            if totalBytesWritten > BackgroundDownloadBody.limit || totalBytesExpectedToWrite > BackgroundDownloadBody.limit {
                bodyFailures[downloadTask.taskIdentifier] = .invalidResponse; downloadTask.cancel()
            }
        }
    }
    public func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        guard session.configuration.identifier == sessionIdentifier else { return }
        lock.withLock {
            barrier.beginEvents()
            guard binding(for: downloadTask)?.kind == .download else {
                bodyFailures[downloadTask.taskIdentifier] = .invalidJournal; downloadTask.cancel(); return
            }
            do { buffers[downloadTask.taskIdentifier] = try BackgroundDownloadBody.consume(location, status: (downloadTask.response as? HTTPURLResponse)?.statusCode) }
            catch { bodyFailures[downloadTask.taskIdentifier] = .invalidResponse }
        }
    }
    public func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard session.configuration.identifier == sessionIdentifier else { return }
        let completion: (CheckedContinuation<UploadResponse, Error>?, Result<UploadResponse, Error>) = lock.withLock {
            barrier.beginEvents(); liveTasks.removeValue(forKey: task.taskIdentifier)
            let waiter = waiters.removeValue(forKey: task.taskIdentifier)
            let body = buffers.removeValue(forKey: task.taskIdentifier)
            let bodyFailure = bodyFailures.removeValue(forKey: task.taskIdentifier)
            guard binding(for: task) != nil, let index = journal.attempts.lastIndex(where: { $0.taskID == task.taskIdentifier }) else {
                do { try refuse(task.taskIdentifier) }
                catch { barrier.response(taskID: task.taskIdentifier, ordinal: nil, liveSuccessorOrdinal: nil) }
                return (waiter, .failure(UploadFailure.invalidJournal))
            }
            let status = (task.response as? HTTPURLResponse)?.statusCode
            var next = journal; next.attempts[index].terminalStatus = status
            if next.attempts[index].terminalReason == nil { next.attempts[index].terminalReason = error == nil ? "http_response" : "network_interrupted" }
            let successor = liveSuccessorOrdinal()
            do { try barrier.recordResponse(taskID: task.taskIdentifier, ordinal: index, liveSuccessorOrdinal: successor) { try persist(next) } }
            catch { return (waiter, .failure(UploadFailure.invalidJournal)) }
            if let failure = bodyFailure { return (waiter, .failure(failure)) }
            if error != nil { return (waiter, .failure(UploadFailure.networkInterrupted)) }
            guard let status, let final = task.response?.url else { return (waiter, .failure(UploadFailure.invalidResponse)) }
            do { try origin.validate(final) } catch { return (waiter, .failure(UploadFailure.untrustedOrigin)) }
            guard let body else { return (waiter, .failure(UploadFailure.invalidResponse)) }
            return (waiter, .success(UploadResponse(status: status, body: (200..<300).contains(status) ? body : Data())))
        }
        completion.0?.resume(with: completion.1)
        // A result delivered without a waiter still requires explicit replay or
        // terminal persistence. The raw response is never persisted by this layer.
    }
}
