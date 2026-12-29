// The confinement of the macOS helper (docs/macos-native-accounts.md, "The
// helper"). The helper holds the owner's grants for calendars, contacts and
// Mail, so before it serves anything it takes from itself what a reader does
// not need: the network, writes outside its two folders, the owner's
// credential stores, other programs, other apps. It then proves two of those
// denials and stops if either does not hold.

import Darwin
import Foundation

/// A reason not to start: one line for the log, then exit 78.
struct StartError: Error {
    let message: String
}

// Under the owner's home: credential stores, neither read nor written. The
// same list as HIDDEN in deploy/macos/mediator-sandbox.sh, held equal by
// tests/test_native_helper_app.py. "name/" is a folder, else one file.
let hiddenPaths = [
    ".ssh/",
    ".gnupg/",
    ".aws/",
    ".azure/",
    ".config/gcloud/",
    ".config/gh/",
    ".config/op/",
    ".docker/",
    ".kube/",
    ".netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    ".claude/",
    ".claude.json",
    "Library/Keychains/",
    "Library/Cookies/",
    "Library/Safari/",
    "Library/Mail/",
    "Library/Messages/",
    "Library/Containers/",
    "Library/Group Containers/",
    "Library/Application Support/Google/",
    "Library/Application Support/Firefox/",
    "Library/Application Support/Microsoft Edge/",
    "Library/Application Support/BraveSoftware/",
    "Library/Application Support/Arc/",
    "Library/Application Support/com.apple.TCC/",
]

let helperFolderName = "Library/Application Support/Tacitus/helper"

// MARK: - Folders

/// The path the kernel has for an open folder: every link resolved, the case
/// of each name as it is on disk. A profile matches these paths.
private func kernelPath(_ fd: Int32) -> String? {
    var buffer = [CChar](repeating: 0, count: Int(MAXPATHLEN))
    guard fcntl(fd, F_GETPATH, &buffer) == 0 else { return nil }
    return String(cString: buffer)
}

/// The owner's home from the account's own record. HOME is the caller's word.
func ownerHome() throws -> String {
    guard let entry = getpwuid(getuid()), let dir = entry.pointee.pw_dir else {
        throw StartError(message: "this account has no home folder on record")
    }
    let fd = open(String(cString: dir), O_RDONLY | O_DIRECTORY | O_CLOEXEC)
    guard fd >= 0 else { throw StartError(message: "the home folder does not open: \(errorName(errno))") }
    defer { close(fd) }
    guard let path = kernelPath(fd) else { throw StartError(message: "the home folder has no path") }
    return path
}

/// The resolved path of a folder that is this user's alone: a folder and not
/// a link to one, owned by this user, mode 0700.
func privateFolder(_ path: String) throws -> String {
    let fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
    guard fd >= 0 else {
        throw StartError(message: "\(path) must be a folder, not a link: \(errorName(errno))")
    }
    defer { close(fd) }
    var info = stat()
    guard fstat(fd, &info) == 0, info.st_uid == getuid(), info.st_mode & 0o7777 == 0o700 else {
        throw StartError(message: "\(path) must be this user's folder, mode 0700")
    }
    guard let resolved = kernelPath(fd) else { throw StartError(message: "\(path) has no path") }
    return resolved
}

func errorName(_ code: Int32) -> String {
    return String(cString: strerror(code))
}

// MARK: - The profile

/// A string of the profile language, quoted as _sbpl_quote does.
func sbplQuote(_ text: String) -> String {
    return "\"" + text.replacingOccurrences(of: "\\", with: "\\\\")
        .replacingOccurrences(of: "\"", with: "\\\"") + "\""
}

/// The helper's profile. `writable` is the folders it may write in: the queue
/// and its own folder for `serve`, none for `call`. A later rule wins over an
/// earlier one, so each denial follows the grant it narrows.
///
/// It reads the owner's other files as before: EventKit, Contacts and
/// osascript read more places than a list could hold. The ways out it leaves
/// are an answer in the queue and Mail, and no verb tells Mail to send.
func helperProfile(home: String, writable: [String]) -> String {
    let folders = writable.map { "\n    (subpath \(sbplQuote($0)))" }.joined()
    let hidden = hiddenPaths.map { name -> String in
        name.hasSuffix("/")
            ? "    (subpath \(sbplQuote(home + "/" + name.dropLast())))"
            : "    (literal \(sbplQuote(home + "/" + name)))"
    }.joined(separator: "\n")
    return """
    (version 1)
    (allow default)
    (deny network*)
    (deny file-write* (subpath "/"))
    (allow file-write*\(folders)
        (subpath "/dev"))
    (deny file-read* file-write*
    \(hidden))
    (deny appleevent-send)
    (allow appleevent-send (appleevent-destination "com.apple.mail"))
    (deny process-exec)
    (allow process-exec (literal "/usr/bin/osascript"))
    (deny lsopen)
    (deny job-creation)
    (deny file-mount file-mount-update file-unmount)
    (deny user-preference-write)
    (deny mach-lookup
        (global-name "com.apple.nsurlsessiond")
        (global-name "com.apple.SecurityServer")
        (global-name "com.apple.securityd.xpc")
        (global-name "com.apple.security.agent")
        (global-name "com.apple.security.authhost")
        (global-name-prefix "com.apple.DiskArbitration.")
        (global-name-prefix "com.apple.diskimages")
        (global-name-prefix "com.apple.storagekitd")
        (global-name-prefix "com.apple.filesystems.fskitd")
        (global-name-prefix "com.apple.fskit.")
        (global-name-prefix "com.apple.netauth."))
    """
}

/// Puts the profile on this process for good; every program it starts
/// inherits it. sandbox_init is looked up by name, so a macOS without it
/// stops the helper here.
func applyProfile(_ profile: String) throws {
    typealias SandboxInit = @convention(c) (
        UnsafePointer<CChar>, UInt64, UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>
    ) -> Int32
    let everywhere = UnsafeMutableRawPointer(bitPattern: -2)  // RTLD_DEFAULT
    guard let symbol = dlsym(everywhere, "sandbox_init") else {
        throw StartError(message: "this macOS has no sandbox_init, so the helper cannot confine itself")
    }
    var reason: UnsafeMutablePointer<CChar>?
    guard unsafeBitCast(symbol, to: SandboxInit.self)(profile, 0, &reason) == 0 else {
        let why = reason.map { String(cString: $0) } ?? errorName(errno)
        throw StartError(message: "the sandbox profile was not applied: \(why)")
    }
}

// MARK: - The proof

/// Tries two things the profile refuses. Only EPERM counts: a refused
/// connection means that the packet went out.
func proveConfined(home: String) throws {
    let net = socket(AF_INET, SOCK_STREAM, 0)
    guard net >= 0 else { throw StartError(message: "no proof: a socket gave \(errorName(errno))") }
    defer { close(net) }
    var address = sockaddr_in()
    address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    address.sin_family = sa_family_t(AF_INET)
    address.sin_port = UInt16(9).bigEndian
    address.sin_addr.s_addr = inet_addr("127.0.0.1")
    let connected = withUnsafePointer(to: &address) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            connect(net, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
        }
    }
    let netError = connected == 0 ? 0 : errno
    guard netError == EPERM else {
        throw StartError(message: "the profile does not hold: a connect gave "
            + (netError == 0 ? "a connection" : errorName(netError)))
    }
    let path = "\(home)/.tacitus-proof-\(UUID().uuidString)"
    let file = open(path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
    let fileError = file >= 0 ? 0 : errno
    if file >= 0 {
        close(file)
        unlink(path)
    }
    guard fileError == EPERM else {
        throw StartError(message: "the profile does not hold: a new file in the home folder gave "
            + (fileError == 0 ? "a file" : errorName(fileError)))
    }
}

/// The profile on, and proved.
func confine(home: String, writable: [String]) throws {
    try applyProfile(helperProfile(home: home, writable: writable))
    try proveConfined(home: home)
}
