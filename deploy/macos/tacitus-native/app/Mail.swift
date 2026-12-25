// The Mail half of the helper: mail.js under /usr/bin/osascript, on a thread
// of its own. A search in Mail takes minutes, and a hung Mail takes for ever,
// so the main thread answers for calendars, contacts and status meanwhile.
// Mail itself does one thing at a time, so its requests run one after the
// other.
//
// The main thread takes every request from the queue (Queue.swift) and hands
// a Mail request over as bytes, never two at once. What the two threads
// share is inside MailWorker, behind its lock.

import CoreServices
import Foundation

// MARK: - The limits

// Seconds. The sender's half is in preprocessor/native_accounts.py
// (DEFAULT_TIMEOUT_S, MAIL_TIMEOUT_S), held equal by
// tests/test_native_helper_app.py.

/// How long a sender waits when its request does not say ("wait").
let appWait: Double = 60
let mailWait: Double = 110
/// The longest wait a request may name.
let longestWait: Double = 600
/// Mail stops this long before its sender does, so the answer still arrives.
let answerMargin: Double = 3
/// How long mail.js may run. A search of a large mailbox takes longer than a
/// read.
let mailLimit: Double = 90
let mailSearchLimit: Double = 105
let mailSearches: Set<String> = ["search-messages", "find-thread"]

// MARK: - The permission

// Asks the system whether this binary may send Apple events to Mail, without
// a prompt unless `ask`. -1743 errAEEventNotPermitted, -1744
// errAEEventWouldRequireUserConsent, -600 procNotFound (Mail not running).
func mailStatus(ask: Bool) -> String {
    let target = NSAppleEventDescriptor(bundleIdentifier: "com.apple.mail")
    guard let desc = target.aeDesc else { return "unknown" }
    let status = AEDeterminePermissionToAutomateTarget(desc, typeWildCard, typeWildCard, ask)
    switch Int(status) {
    case 0: return "authorized"
    case -1743: return "denied"
    case -1744: return "not-determined"
    case -600: return "mail-not-running"
    default: return "error \(status)"
    }
}

/// Whether Mail runs. It throws where Mail runs and may not be read: the
/// first Apple event would put up the prompt, which only `request-access`
/// does.
func requireMail() throws -> Bool {
    let state = mailStatus(ask: false)
    switch state {
    case "authorized": return true
    case "mail-not-running": return false
    case "not-determined": throw HelperError(code: "not-determined", message: "Mail access is not-determined")
    case "denied": throw HelperError(code: "permission-denied", message: "Mail access is denied")
    default: throw HelperError(code: "internal", message: "Mail access is unknown: \(state)")
    }
}

// MARK: - The thread

final class MailWorker {
    // Serial: a request runs after the one before it.
    private let thread = DispatchQueue(label: "org.ea-system.tacitus-native.mail", autoreleaseFrequency: .workItem)
    private let lock = NSCondition()
    private var taken = false
    private var overdue = DispatchTime.distantFuture
    private var script: Process?
    private var stopped = false

    private func locked<T>(_ body: () throws -> T) rethrows -> T {
        lock.lock()
        defer { lock.unlock() }
        return try body()
    }

    var isFree: Bool { return locked { !taken } }

    /// Reserves the thread for one request; false while it has one.
    func take() -> Bool {
        return locked {
            if taken || stopped { return false }
            taken = true
            return true
        }
    }

    func release() {
        locked {
            taken = false
            overdue = .distantFuture
            lock.broadcast()
        }
    }

    /// Runs `body` on the thread that `take` reserved, then frees it. `body`
    /// also writes the answer, so a free worker has answered.
    func work(until: Date, _ body: @escaping () -> Void) {
        // DispatchTime stands still while the Mac sleeps, as `body` does.
        locked { overdue = .now() + max(0, until.timeIntervalSinceNow) + 10 }
        thread.async {
            body()
            self.release()
        }
    }

    /// True for a request that runs on after its sender's wait and after the
    /// end of its script: something in macOS did not return.
    var isStuck: Bool { return locked { taken && .now() > overdue } }

    /// Starts the script, unless the helper is about to stop.
    func start(_ process: Process) throws {
        try locked {
            guard !stopped else { throw stoppedError }
            try process.run()
            script = process
        }
    }

    /// Ends the script now. SIGKILL, since it holds nothing to put in order.
    func end(_ process: Process) {
        locked {
            guard script === process, process.isRunning else { return }
            kill(process.processIdentifier, SIGKILL)
        }
    }

    /// The script is over. True where the helper is stopping.
    func ended() -> Bool {
        return locked {
            script = nil
            return stopped
        }
    }

    /// Before the helper stops: takes no more, ends the script and waits a
    /// moment for the answer to its sender.
    func stop() {
        locked {
            stopped = true
            if let process = script, process.isRunning { kill(process.processIdentifier, SIGKILL) }
            let end = Date(timeIntervalSinceNow: 2)
            while taken && lock.wait(until: end) {}
        }
    }
}

let stoppedError = HelperError(code: "internal", message: "the helper stopped while it read Mail; ask again")
let mailWorker = MailWorker()

// MARK: - The script

// The script is `mailScriptSource`, which build-app.sh generates from
// mail.js, so nothing is loaded from beside the program. It goes to osascript
// as an argument and the request goes on stdin, as data.
func runMail(verb: String, args: JSONObject, until: Date) throws -> JSONObject {
    let running = try requireMail()
    let seconds = min(mailSearches.contains(verb) ? mailSearchLimit : mailLimit,
                      until.timeIntervalSinceNow - answerMargin)
    guard seconds > 0 else { throw HelperError(code: "timeout", message: lateMessage) }
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
    process.arguments = ["-l", "JavaScript", "-e", mailScriptSource]
    let input = Pipe(), output = Pipe(), errors = Pipe()
    process.standardInput = input
    process.standardOutput = output
    process.standardError = errors
    // Not left to the last reference: the timer below holds the process, and
    // so its pipes, until its time comes, also when it is cancelled.
    defer { for pipe in [output, errors] { try? pipe.fileHandleForReading.close() } }
    // A Mail that starts after the look above has no permission yet, so the
    // script leaves it alone.
    let request = try JSONSerialization.data(withJSONObject: ["verb": verb, "args": args, "mail_running": running])
    try mailWorker.start(process)
    // Before the write: a script that does not read holds a large request.
    let timer = DispatchWorkItem { mailWorker.end(process) }
    DispatchQueue.global().asyncAfter(deadline: .now() + seconds, execute: timer)
    try? input.fileHandleForWriting.write(contentsOf: request)
    try? input.fileHandleForWriting.close()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    timer.cancel()
    let stopping = mailWorker.ended()
    guard let answer = (try? JSONSerialization.jsonObject(with: data)) as? JSONObject else {
        if stopping { throw stoppedError }
        if process.terminationReason == .uncaughtSignal {
            throw HelperError(code: "timeout", message: "Mail did not finish in \(Int(seconds.rounded())) seconds")
        }
        let tail = String(decoding: errors.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        throw HelperError(code: "internal", message: "mail.js gave no answer: \(tail.suffix(300))")
    }
    if answer["ok"] as? Bool == true, let result = answer["result"] as? JSONObject {
        return result
    }
    let error = answer["error"] as? JSONObject ?? [:]
    throw HelperError(code: error["code"] as? String ?? "internal",
                      message: error["message"] as? String ?? "mail.js failed")
}
