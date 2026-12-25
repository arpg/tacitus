// The request queue (docs/macos-native-accounts.md, "The transports"): the
// owner-private folder where the Python side leaves req-<id>.json and reads
// resp-<id>.json. The helper takes nothing in it on trust: a request is one
// plain file of this user, opened without following a link and without
// waiting, and read from the descriptor that was checked.

import Darwin
import Foundation
import Security

let maxRequestBytes = 1024 * 1024

// The log's own clock and lock: both threads write lines.
private let logLock = NSLock()
private let logTime: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    f.timeZone = TimeZone.current
    return f
}()

/// One line in the helper's log (standard error).
func say(_ text: String) {
    let line = text.replacingOccurrences(of: "\n", with: " ")
    logLock.lock()
    defer { logLock.unlock() }
    FileHandle.standardError.write(Data("\(logTime.string(from: Date())) Tacitus: \(line)\n".utf8))
}

/// A file this process makes: a new file, never an old one or a link's
/// target, whole before it has its name.
func writeWhole(_ data: Data, to target: String, in folder: String) throws {
    let draft = "\(folder)/.\(UUID().uuidString).tmp"
    let fd = open(draft, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
    guard fd >= 0 else { throw StartError(message: "no new file in \(folder): \(errorName(errno))") }
    let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
    do {
        try handle.write(contentsOf: data)
    } catch {
        close(fd)
        unlink(draft)
        throw error
    }
    close(fd)
    guard rename(draft, "\(folder)/\(target)") == 0 else {
        let code = errno
        unlink(draft)
        throw StartError(message: "\(target) was not written: \(errorName(code))")
    }
}

/// Why a request was not read.
struct Refusal: Error {
    let reason: String
}

/// The bytes of a request and when it was placed, or why it is refused.
/// O_NOFOLLOW stops at a link; O_NONBLOCK returns at once from a pipe with no
/// writer; the checks and the reads are of the one descriptor, so a swapped
/// name changes nothing.
func readRequest(_ path: String) throws -> (data: Data, placed: Date) {
    let fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
    guard fd >= 0 else {
        throw Refusal(reason: errno == ELOOP ? "it is a link" : errorName(errno))
    }
    defer { close(fd) }
    var info = stat()
    guard fstat(fd, &info) == 0 else { throw Refusal(reason: errorName(errno)) }
    guard info.st_mode & S_IFMT == S_IFREG else { throw Refusal(reason: "it is not a plain file") }
    guard info.st_uid == getuid() else { throw Refusal(reason: "it is another user's") }
    guard info.st_nlink == 1 else { throw Refusal(reason: "it has a second name") }
    guard info.st_mode & 0o022 == 0 else { throw Refusal(reason: "other users may write it") }
    guard info.st_size <= maxRequestBytes else { throw Refusal(reason: "it is too large") }
    let placed = Date(timeIntervalSince1970: Double(info.st_mtimespec.tv_sec)
        + Double(info.st_mtimespec.tv_nsec) / 1_000_000_000)
    var data = Data()
    var chunk = [UInt8](repeating: 0, count: 65536)
    while true {
        let n = read(fd, &chunk, chunk.count)
        if n < 0 && errno == EINTR { continue }
        guard n >= 0 else { throw Refusal(reason: errorName(errno)) }
        if n == 0 { return (data, placed) }
        data.append(contentsOf: chunk[0..<n])
        guard data.count <= maxRequestBytes else { throw Refusal(reason: "it is too large") }
    }
}

/// Takes a claimed name away: a file, a link itself, a pipe, an empty folder.
/// A folder with something in it stays, put aside under its claimed name: the
/// helper does not walk a tree another process made.
func discard(_ path: String) {
    if remove(path) != 0 { say("\(path) was not removed: \(errorName(errno))") }
}

/// One log line and the answer to a request that is not served.
func refused(_ id: String, _ reason: String) -> Data {
    say("refused the request \(id): \(reason)")
    return refusal(id: id, code: "bad-request", message: "the request was refused: \(reason)")
}

let lateMessage = "the helper came to this request too late to answer it in time"

/// What the queue has to know of a request before anyone works on it: whether
/// it is for Mail, when it was placed, and until when its sender waits.
struct Errand {
    let isMail: Bool
    let placed: Date
    let until: Date

    init(_ data: Data, placed: Date) {
        let request = (try? JSONSerialization.jsonObject(with: data)) as? JSONObject
        isMail = mailVerbs.contains(request?["verb"] as? String ?? "")
        self.placed = placed
        let said = request?["wait"] as? Double ?? 0
        let wait = said > 0 && said <= longestWait ? said : (isMail ? mailWait : appWait)
        // A time in the future is another clock's: no reason to work longer.
        until = min(placed, Date()).addingTimeInterval(wait)
    }

    /// Nobody waits for the answer any more, or not long enough for Mail.
    var isLate: Bool { return until.timeIntervalSinceNow <= (isMail ? answerMargin : 0) }
}

/// What `serveRequests` keeps from one poll to the next, by file name.
struct QueueNotes {
    /// The names macOS did not let it claim or remove: each has one log line,
    /// not one at every poll. Such a request is never served later.
    var locked: Set<String> = []
    /// The requests it has looked at and left where they are.
    var seen: [String: Errand] = [:]
}

func deliver(_ reply: Data, to id: String, in queue: String) {
    do {
        try writeWhole(reply, to: "resp-\(id).json", in: queue)
    } catch {
        say("no answer to \(id): \((error as? StartError)?.message ?? String(describing: error))")
    }
}

/// Takes away what nobody will: an answer whose sender is gone, and a file
/// that a helper left when it was ended. Plain files of this user only, and
/// none that is younger than the longest wait.
func sweep(_ queue: String, _ found: [String], notes: inout QueueNotes) {
    for name in found where name.hasPrefix("resp-") || name.hasSuffix(".work") || name.hasSuffix(".tmp") {
        var info = stat()
        guard lstat("\(queue)/\(name)", &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_uid == getuid(),
              Date().timeIntervalSince1970 - Double(info.st_mtimespec.tv_sec) > longestWait else { continue }
        let path = "\(queue)/\(name)"
        let failed = remove(path) == 0 ? 0 : errno
        if failed != 0 && notes.locked.insert(name).inserted {
            say("\(path) was not removed: \(errorName(failed))")
        }
    }
}

/// Every request in the queue now, the oldest first, each claimed, checked,
/// answered, until `replaced`: the rest is for the next app.
///
/// Only the main thread comes here, so no request is claimed twice. A Mail
/// request goes to Mail's thread. While that has one, the next stays in the
/// queue under its own name: its sender can withdraw it, and an update or a
/// stop leaves it to the next app.
func serveRequests(queue: String, names: NSRegularExpression, notes: inout QueueNotes, mail: MailWorker,
                   replaced: () -> Bool) {
    let found = (try? FileManager.default.contentsOfDirectory(atPath: queue)) ?? []
    let present = Set(found)
    notes.locked.formIntersection(present)
    notes.seen = notes.seen.filter { present.contains($0.key) }
    sweep(queue, found, notes: &notes)
    var requests: [(name: String, id: String, placed: Date)] = []
    for name in found {
        guard let match = names.firstMatch(in: name, range: NSRange(name.startIndex..., in: name)),
              let idRange = Range(match.range(at: 1), in: name) else { continue }
        // One that is not read here is refused under its claim, below.
        if notes.seen[name] == nil && !notes.locked.contains(name),
           let (data, placed) = try? readRequest("\(queue)/\(name)") {
            notes.seen[name] = Errand(data, placed: placed)
        }
        requests.append((name, String(name[idRange]), notes.seen[name]?.placed ?? .distantPast))
    }
    // Mail may become free during the pass. What is left then is newer than a
    // request that was passed over, so it waits for the next pass too.
    var mailWasBusy = false
    for (name, id, _) in requests.sorted(by: { ($0.placed, $0.name) < ($1.placed, $1.name) }) {
        if replaced() { return }
        let looked = notes.seen[name]
        var reserved = false
        if let looked = looked, looked.isMail, !looked.isLate {
            guard !mailWasBusy, mail.take() else {
                mailWasBusy = true
                continue
            }
            reserved = true
        }
        defer { if reserved { mail.release() } }
        // The claim is a rename, so one server takes the request, to a name
        // nobody else knows.
        let claimed = "\(queue)/.\(UUID().uuidString).work"
        let claim = rename("\(queue)/\(name)", claimed) == 0 ? 0 : errno
        // ENOENT: its sender withdrew it.
        if claim == ENOENT || (claim != 0 && notes.locked.contains(name)) { continue }
        let reply: Data
        if claim != 0 {
            notes.locked.insert(name)
            notes.seen[name] = nil
            reply = refused(id, "it cannot be taken: \(errorName(claim))")
        } else if notes.locked.contains(name) {
            discard(claimed)
            continue
        } else {
            do {
                // Read again: what counts is the file under the claim.
                let (data, placed) = try readRequest(claimed)
                discard(claimed)
                let errand = Errand(data, placed: placed)
                if errand.isLate {
                    reply = refusal(id: id, code: "timeout", message: lateMessage)
                } else if !errand.isMail {
                    reply = answer(data, until: errand.until)
                } else if reserved {
                    reserved = false
                    mail.work(until: errand.until) { deliver(answer(data, until: errand.until), to: id, in: queue) }
                    continue
                } else {
                    reply = refused(id, "it changed while it waited")
                }
            } catch {
                discard(claimed)
                reply = refused(id, (error as? Refusal)?.reason ?? String(describing: error))
            }
        }
        deliver(reply, to: id, in: queue)
    }
}

// MARK: - The running copy

/// The device and inode a path names now.
struct FileIdentity: Equatable {
    let device: dev_t
    let inode: ino_t

    init?(_ path: String) {
        var info = stat()
        guard stat(path, &info) == 0 else { return nil }
        device = info.st_dev
        inode = info.st_ino
    }
}

func executablePath() -> String? {
    var size: UInt32 = 0
    _NSGetExecutablePath(nil, &size)
    var buffer = [CChar](repeating: 0, count: Int(size))
    guard _NSGetExecutablePath(&buffer, &size) == 0 else { return nil }
    return String(cString: buffer)
}

func hexadecimal(_ bytes: some Sequence<UInt8>) -> String {
    return bytes.map { String(format: "%02x", $0) }.joined()
}

/// The code hash of this process, from the kernel. The Security framework
/// answers from the file at the app's path, which an update may have
/// replaced since.
func runningCodeHash() throws -> String {
    typealias CodeSigningOperation = @convention(c) (pid_t, UInt32, UnsafeMutableRawPointer, Int) -> Int32
    var hash = [UInt8](repeating: 0, count: 20)
    let everywhere = UnsafeMutableRawPointer(bitPattern: -2)  // RTLD_DEFAULT
    guard let symbol = dlsym(everywhere, "csops"),
          unsafeBitCast(symbol, to: CodeSigningOperation.self)(getpid(), 5, &hash, hash.count) == 0  // CS_OPS_CDHASH
    else { throw StartError(message: "this copy of the app has no code signature to report") }
    return hexadecimal(hash)
}

/// The code hash of the program at a path, for the processor this copy runs as.
func codeHash(onDisk path: String) throws -> String {
    #if arch(arm64)
    let processor = "arm64"
    #else
    let processor = "x86_64"
    #endif
    var code: SecStaticCode?
    var info: CFDictionary?
    let url = URL(fileURLWithPath: path) as CFURL
    let half = [kSecCodeAttributeArchitecture as String: processor] as CFDictionary
    guard SecStaticCodeCreateWithPathAndAttributes(url, [], half, &code) == errSecSuccess, let code = code,
          SecCodeCopySigningInformation(code, [], &info) == errSecSuccess,
          let hash = (info as? [String: Any])?[kSecCodeInfoUnique as String] as? Data else {
        throw StartError(message: "the app on disk has no code signature to read")
    }
    return hexadecimal(hash)
}

/// helper/running.json: which app is running, for the doctor.
func writeRunning(_ codeHash: String, folder: String) throws {
    let record: JSONObject = [
        "code_hash": codeHash,
        "pid": Int(getpid()),
        "started": isoOut.string(from: Date()),
        "version": helperVersion,
    ]
    let data = try JSONSerialization.data(withJSONObject: record, options: [.sortedKeys])
    try writeWhole(data, to: "running.json", in: folder)
}

// MARK: - Serving

let replacedLine = "the app on disk was replaced; stopping so the new one starts"

/// Ends the helper on SIGTERM (a logout, an update's `bootout`): the sender of
/// the Mail request that runs gets an answer first, and its script does not
/// outlive the helper. The handler does nothing by itself; an ignored signal
/// would be ignored in the script too.
func stopOnTerm() -> DispatchSourceSignal {
    signal(SIGTERM) { _ in }
    let source = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .global())
    source.setEventHandler {
        mailWorker.stop()
        _exit(0)
    }
    source.resume()
    return source
}

/// Confines the process, then answers requests until the app on disk is
/// another one. It returns 0 then, after the Mail request that runs: the
/// launch agent's KeepAlive starts the new app.
func serve(queue: String) throws -> Int32 {
    let home = try ownerHome()
    let queue = try privateFolder(queue)
    let folder = try privateFolder("\(home)/\(helperFolderName)")
    guard let program = executablePath(), let started = FileIdentity(program) else {
        throw StartError(message: "the app is not where it was started from")
    }
    try confine(home: home, writable: [queue, folder])
    // An update may have come between the start and `started`, which then
    // names the new app's file: what tells is the hash.
    let running = try runningCodeHash()
    guard try codeHash(onDisk: program) == running else {
        say(replacedLine)
        return 0
    }
    try writeRunning(running, folder: folder)
    prompts.wait = 15
    say("serving, version \(helperVersion)")
    let names = try NSRegularExpression(pattern: "^req-([0-9a-f]{32})\\.json$")
    // No app at the path is the moment inside a swap, not an update.
    func replaced() -> Bool { return FileIdentity(program).map { $0 != started } ?? false }
    let term = stopOnTerm()
    defer { term.cancel() }
    var notes = QueueNotes()
    while true {
        autoreleasepool {
            serveRequests(queue: queue, names: names, notes: &notes, mail: mailWorker, replaced: replaced)
        }
        if replaced() && mailWorker.isFree {
            say(replacedLine)
            return 0
        }
        if mailWorker.isStuck {
            say("a Mail request did not come back; stopping so that a new start can read Mail")
            return 70
        }
        // The run loop delivers EventKit's change notifications between polls.
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.2))
    }
}
