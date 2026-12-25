// The request queue (docs/macos-native-accounts.md, "The transports"): the
// owner-private folder where the Python side leaves req-<id>.json and reads
// resp-<id>.json. The helper takes nothing in it on trust: a request is one
// plain file of this user, opened without following a link and without
// waiting, and read from the descriptor that was checked.

import Darwin
import Foundation
import Security

let maxRequestBytes = 1024 * 1024

/// One line in the helper's log (standard error).
func say(_ text: String) {
    let line = text.replacingOccurrences(of: "\n", with: " ")
    FileHandle.standardError.write(Data("\(isoOut.string(from: Date())) Tacitus: \(line)\n".utf8))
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

/// The bytes of a claimed request, or why it is refused. O_NOFOLLOW stops at
/// a link; O_NONBLOCK returns at once from a pipe with no writer; the checks
/// and the reads are of the one descriptor, so a swapped name changes
/// nothing.
func readRequest(_ path: String) throws -> Data {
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
    var data = Data()
    var chunk = [UInt8](repeating: 0, count: 65536)
    while true {
        let n = read(fd, &chunk, chunk.count)
        if n < 0 && errno == EINTR { continue }
        guard n >= 0 else { throw Refusal(reason: errorName(errno)) }
        if n == 0 { return data }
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

/// Every request in the queue now, each claimed, checked, answered, until
/// `replaced`: the rest is for the next app. `locked` has the names macOS did
/// not let it claim: each is refused once, not at every poll, and never served
/// later.
func serveRequests(queue: String, names: NSRegularExpression, locked: inout Set<String>, replaced: () -> Bool) {
    let found = ((try? FileManager.default.contentsOfDirectory(atPath: queue)) ?? []).sorted()
    locked.formIntersection(found)
    for name in found {
        guard let match = names.firstMatch(in: name, range: NSRange(name.startIndex..., in: name)),
              let idRange = Range(match.range(at: 1), in: name) else { continue }
        if replaced() { return }
        let id = String(name[idRange])
        // The claim is a rename, so one server takes the request, to a name
        // nobody else knows.
        let claimed = "\(queue)/.\(UUID().uuidString).work"
        let claim = rename("\(queue)/\(name)", claimed) == 0 ? 0 : errno
        // ENOENT: its sender withdrew it.
        if claim == ENOENT || (claim != 0 && locked.contains(name)) { continue }
        let reply: Data
        if claim != 0 {
            locked.insert(name)
            reply = refused(id, "it cannot be taken: \(errorName(claim))")
        } else if locked.contains(name) {
            discard(claimed)
            continue
        } else {
            do {
                let data = try readRequest(claimed)
                discard(claimed)
                reply = answer(data)
            } catch {
                discard(claimed)
                reply = refused(id, (error as? Refusal)?.reason ?? String(describing: error))
            }
        }
        do {
            try writeWhole(reply, to: "resp-\(id).json", in: queue)
        } catch {
            say("no answer to \(id): \((error as? StartError)?.message ?? String(describing: error))")
        }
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

/// Confines the process, then answers requests until the app on disk is
/// another one. It returns 0 then: the launch agent's KeepAlive starts the
/// new app.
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
    var locked: Set<String> = []
    while true {
        autoreleasepool { serveRequests(queue: queue, names: names, locked: &locked, replaced: replaced) }
        if replaced() {
            say(replacedLine)
            return 0
        }
        // The run loop delivers EventKit's change notifications between polls.
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.2))
    }
}
