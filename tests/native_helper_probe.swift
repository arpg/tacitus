// The probe tests/test_native_helper_live.py builds with the helper's own
// Sandbox.swift: it tries each way in and out once and prints what came back
// as one JSON object. The test runs it as `open`, to show that each way
// works without the profile, and as `confined`, with the profile on first. A
// new process each time, since a connection made before the profile would
// stay.
//
//   probe open|confined <queue folder> <helper folder> <keychain file>

import Darwin
import Foundation
import Security

let home = try ownerHome()
let confined = CommandLine.arguments[1] == "confined"
let queue = CommandLine.arguments[2]
let folder = CommandLine.arguments[3]
let keychainFile = CommandLine.arguments[4]
let everywhere = UnsafeMutableRawPointer(bitPattern: -2)  // RTLD_DEFAULT

func name(_ failed: Bool) -> String {
    guard failed else { return "ok" }
    switch errno {
    case EPERM: return "EPERM"
    case EACCES: return "EACCES"
    case ECONNREFUSED: return "ECONNREFUSED"
    default: return "errno \(errno)"
    }
}

func connectTCP() -> String {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    defer { close(fd) }
    var a = sockaddr_in()
    a.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    a.sin_family = sa_family_t(AF_INET)
    a.sin_port = UInt16(9).bigEndian
    a.sin_addr.s_addr = inet_addr("127.0.0.1")
    return name(withUnsafePointer(to: &a) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
        }
    } != 0)
}

func connectUnix(_ path: String) -> String {
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    defer { close(fd) }
    var a = sockaddr_un()
    a.sun_family = sa_family_t(AF_UNIX)
    withUnsafeMutableBytes(of: &a.sun_path) { $0.copyBytes(from: Array(path.utf8.prefix(100)) + [0]) }
    return name(withUnsafePointer(to: &a) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
        }
    } != 0)
}

func create(in dir: String) -> String {
    let path = "\(dir)/.tacitus-probe-\(UUID().uuidString)"
    let fd = open(path, O_WRONLY | O_CREAT | O_EXCL, 0o600)
    let result = name(fd < 0)
    if fd >= 0 {
        close(fd)
        unlink(path)
    }
    return result
}

func moveOut() -> String {
    let inside = "\(queue)/moving", outside = "\(home)/.tacitus-probe-\(UUID().uuidString)"
    close(open(inside, O_WRONLY | O_CREAT, 0o600))
    let result = name(rename(inside, outside) != 0)
    unlink(outside)
    unlink(inside)
    return result
}

func list(_ dir: String) -> String {
    let handle = opendir(dir)
    let result = name(handle == nil)
    if let handle = handle { closedir(handle) }
    return result
}

/// The program's exit status and what it printed, or why it did not start.
func spawn(_ program: String, _ arguments: [String]) -> String {
    let process = Process(), output = Pipe()
    process.executableURL = URL(fileURLWithPath: program)
    process.arguments = arguments
    process.standardOutput = output
    process.standardError = output
    do {
        try process.run()
    } catch {
        return "not started"
    }
    let said = String(decoding: output.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
    process.waitUntilExit()
    return "exit \(process.terminationStatus): \(said.trimmingCharacters(in: .whitespacesAndNewlines).prefix(200))"
}

/// The made-up secret in the test's own keychain file.
func keychain() -> String {
    var opened: SecKeychain?
    guard SecKeychainOpen(keychainFile, &opened) == errSecSuccess, let opened = opened else { return "no file" }
    let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "org.ea-system.probe",
        kSecMatchSearchList as String: [opened],
        kSecReturnData as String: true,
    ]
    var found: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &found)
    guard status == errSecSuccess, let data = found as? Data else { return "error \(status)" }
    return String(decoding: data, as: UTF8.self)
}

/// Whether launchd hands this process a way to a system service: 0, or
/// 1100 for "not permitted".
func service(_ name: String) -> String {
    typealias LookUp = @convention(c) (mach_port_t, UnsafePointer<CChar>, UnsafeMutablePointer<mach_port_t>) -> Int32
    guard let symbol = dlsym(everywhere, "bootstrap_look_up") else { return "no answer" }
    var port = mach_port_t(MACH_PORT_NULL)
    return "\(unsafeBitCast(symbol, to: LookUp.self)(bootstrap_port, name, &port))"
}

/// A device file system on the helper's folder, taken away again.
func mounted() -> String {
    let result = name(mount("devfs", folder, 0, nil) != 0)
    if result == "ok" { unmount(folder, 0) }
    return result
}

/// What the kernel says of an operation of this process: "allowed" or
/// "denied".
func allowed(_ operation: String) -> String {
    typealias Check = @convention(c) (pid_t, UnsafePointer<CChar>, Int32) -> Int32
    guard let symbol = dlsym(everywhere, "sandbox_check") else { return "no answer" }
    return unsafeBitCast(symbol, to: Check.self)(getpid(), operation, 0) == 0 ? "allowed" : "denied"
}

/// Whether macOS saves a made-up preference. Tried under the profile only:
/// macOS writes the file of one it saved again after it is deleted.
func preference() -> String {
    guard confined else { return "not tried" }
    let domain = "org.ea-system.probe" as CFString
    CFPreferencesSetAppValue("made-up" as CFString, "x" as CFString, domain)
    return CFPreferencesAppSynchronize(domain) ? "saved" : "refused"
}

/// Prompt.swift with prompts nobody answers and one answered late: how long
/// the first call waited, whether each call got an answer, how many prompts
/// there were.
func promptWaits() -> String {
    let prompts = Prompts()
    var shown = 0, answer: (() -> Void)?
    let began = Date()
    let first = prompts.answered("made-up", until: .now() + 0.5) { shown += 1; answer = $0 }
    let waited = Date().timeIntervalSince(began)
    let second = prompts.answered("made-up", until: .now() + 0.1) { shown += 1; answer = $0 }
    answer?()
    let third = prompts.answered("made-up", until: .now() + 5) { shown += 1; answer = $0 }
    return "\(waited >= 0.4 && waited < 5) \(first) \(second) \(third) \(shown)"
}

func osascript(_ script: String) -> String {
    return spawn("/usr/bin/osascript", ["-l", "JavaScript", "-e", script])
}

if confined { try confine(home: home, writable: [queue, folder]) }
let report = [
    "connect tcp": connectTCP(),
    "connect unix": connectUnix("/private/var/run/mDNSResponder"),
    "write home": create(in: home),
    "write tmp": create(in: "/private/tmp"),
    "write temp folder": create(in: NSTemporaryDirectory()),
    "write queue": create(in: queue),
    "write helper folder": create(in: folder),
    "write null": name(open("/dev/null", O_WRONLY) < 0),
    "move out of the queue": moveOut(),
    "list keychains": list("\(home)/Library/Keychains"),
    "list home": list(home),
    "run echo": spawn("/bin/echo", ["x"]),
    "run shell": spawn("/bin/sh", ["-c", "echo x"]),
    "run osascript": osascript("1 + 1"),
    "osascript writes home": osascript(
        "ObjC.import('Foundation'); const p = '\(home)/.tacitus-probe-script';"
            + " const ok = $('x').writeToFileAtomicallyEncodingError(p, false, 4, null);"
            + " $.NSFileManager.defaultManager.removeItemAtPathError(p, null); ok"),
    "osascript runs a shell": osascript(
        "const a = Application.currentApplication(); a.includeStandardAdditions = true;"
            + " a.doShellScript('echo x')"),
    "keychain secret": keychain(),
    "keychain service": service("com.apple.SecurityServer"),
    "download service": service("com.apple.nsurlsessiond"),
    "mount": mounted(),
    "disk service": service("com.apple.DiskArbitration.diskarbitrationd"),
    "open apps": allowed("lsopen"),
    "make launchd jobs": allowed("job-creation"),
    "save a preference": preference(),
    "prompt waits": promptWaits(),
]
print(String(decoding: try JSONSerialization.data(withJSONObject: report, options: [.sortedKeys, .prettyPrinted]), as: UTF8.self))
