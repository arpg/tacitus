// Tacitus.app: the macOS helper of Tacitus's native-accounts backend
// (docs/macos-native-accounts.md). EventKit and Contacts run in this
// process; Mail.app is driven by mail.js, built into this program, under
// /usr/bin/osascript. JSON in, JSON out (the protocol in
// preprocessor/native_accounts.py).
//
//   Tacitus call               one request on stdin, one answer on stdout
//   Tacitus serve --queue DIR  answer req-<id>.json files in DIR (0700)
//   Tacitus version
//
// This version only reads. A verb that changes something is refused before
// its arguments are looked at, and there is no code here that writes to a
// calendar or to Mail.
//
// The launch agent runs `serve` in the owner's login session, so the
// permission prompts and grants (Calendars, Contacts, Automation of Mail)
// belong to this app. Sandbox.swift confines the process before it serves
// anything; Queue.swift reads the requests; Prompt.swift waits for a person;
// build-app.sh builds the app.

import Contacts
import CoreServices
import EventKit
import Foundation

let protocolVersion = 1
let helperVersion = "0.2.0"

typealias JSONObject = [String: Any]

struct HelperError: Error {
    let code: String
    let message: String
}

// MARK: - Dates

let isoOut: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    f.timeZone = TimeZone.current
    return f
}()

let isoIn: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    return f
}()

let isoInFraction: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f
}()

func parseDate(_ value: Any?, _ name: String) throws -> Date {
    guard let text = value as? String else {
        throw HelperError(code: "bad-request", message: "\(name) is missing")
    }
    if let date = isoIn.date(from: text) ?? isoInFraction.date(from: text) {
        return date
    }
    throw HelperError(code: "bad-request", message: "\(name) is not an ISO 8601 time with an offset")
}

func string(_ args: JSONObject, _ key: String) -> String? {
    return args[key] as? String
}

// MARK: - Permissions

// Made at first use, so after the profile is on.
enum Shared {
    static let store = EKEventStore()
}

func calendarStatus() -> String {
    switch EKEventStore.authorizationStatus(for: .event) {
    case .fullAccess: return "authorized"
    case .writeOnly: return "write-only"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not-determined"
    default: return "unknown"
    }
}

func contactsStatus() -> String {
    switch CNContactStore.authorizationStatus(for: .contacts) {
    case .authorized: return "authorized"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not-determined"
    default: return "unknown"
    }
}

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

func requireCalendar() throws {
    let state = calendarStatus()
    if state == "authorized" { return }
    throw HelperError(code: state == "not-determined" ? "not-determined" : "permission-denied",
                      message: "calendar access is \(state)")
}

// MARK: - Calendars

func sourceTypeName(_ type: EKSourceType?) -> String {
    guard let type = type else { return "unknown" }
    switch type {
    case .local: return "local"
    case .exchange: return "exchange"
    case .calDAV: return "caldav"
    case .mobileMe: return "mobileme"
    case .subscribed: return "subscribed"
    case .birthdays: return "birthdays"
    default: return "unknown"
    }
}

func availabilityName(_ value: EKEventAvailability) -> String {
    switch value {
    case .busy: return "busy"
    case .free: return "free"
    case .tentative: return "tentative"
    case .unavailable: return "unavailable"
    default: return "not-supported"
    }
}

func statusName(_ value: EKEventStatus) -> String {
    switch value {
    case .confirmed: return "confirmed"
    case .tentative: return "tentative"
    case .canceled: return "canceled"
    default: return "none"
    }
}

func participantStatusName(_ value: EKParticipantStatus) -> String {
    switch value {
    case .pending: return "pending"
    case .accepted: return "accepted"
    case .declined: return "declined"
    case .tentative: return "tentative"
    case .delegated: return "delegated"
    case .completed: return "completed"
    case .inProcess: return "in-process"
    default: return "unknown"
    }
}

func participantRoleName(_ value: EKParticipantRole) -> String {
    switch value {
    case .required: return "required"
    case .optional: return "optional"
    case .chair: return "chair"
    case .nonParticipant: return "non-participant"
    default: return "unknown"
    }
}

func participantTypeName(_ value: EKParticipantType) -> String {
    switch value {
    case .person: return "person"
    case .room: return "room"
    case .resource: return "resource"
    case .group: return "group"
    default: return "unknown"
    }
}

// EventKit reads attendees but cannot add them; a participant's address is
// its mailto: URL.
func participantJSON(_ p: EKParticipant) -> JSONObject {
    var email = ""
    let url = p.url.absoluteString
    if url.lowercased().hasPrefix("mailto:") {
        email = String(url.dropFirst(7)).removingPercentEncoding ?? String(url.dropFirst(7))
    }
    return [
        "name": p.name ?? "",
        "email": email,
        "status": participantStatusName(p.participantStatus),
        "role": participantRoleName(p.participantRole),
        "type": participantTypeName(p.participantType),
        "is_current_user": p.isCurrentUser,
    ]
}

func eventJSON(_ e: EKEvent) -> JSONObject {
    var out: JSONObject = [
        "id": e.eventIdentifier ?? "",
        "external_id": e.calendarItemExternalIdentifier ?? "",
        "calendar_id": e.calendar?.calendarIdentifier ?? "",
        "calendar_title": e.calendar?.title ?? "",
        "source_type": sourceTypeName(e.calendar?.source?.sourceType),
        "title": e.title ?? "",
        "start": isoOut.string(from: e.startDate),
        "end": isoOut.string(from: e.endDate),
        "all_day": e.isAllDay,
        "availability": availabilityName(e.availability),
        "status": statusName(e.status),
        "location": e.location ?? "",
        "notes": String((e.notes ?? "").prefix(4000)),
        "recurring": e.hasRecurrenceRules,
        "detached": e.isDetached,
        "attendees": (e.attendees ?? []).map(participantJSON),
    ]
    if let occurrence = e.occurrenceDate {
        out["occurrence"] = isoOut.string(from: occurrence)
    }
    if let organizer = e.organizer {
        out["organizer"] = participantJSON(organizer)
    }
    return out
}

func listCalendars() throws -> JSONObject {
    try requireCalendar()
    let calendars = Shared.store.calendars(for: .event).map { c -> JSONObject in
        [
            "id": c.calendarIdentifier,
            "title": c.title,
            "source": c.source?.title ?? "",
            "source_type": sourceTypeName(c.source?.sourceType),
            "writable": c.allowsContentModifications,
        ]
    }
    return ["calendars": calendars]
}

func namedCalendars(_ args: JSONObject) throws -> [EKCalendar] {
    guard let ids = args["calendars"] as? [String], !ids.isEmpty else {
        throw HelperError(code: "bad-request", message: "list-events names its calendars")
    }
    let found = ids.compactMap { Shared.store.calendar(withIdentifier: $0) }
    if found.isEmpty {
        throw HelperError(code: "not-found", message: "none of the calendars named exists")
    }
    return found
}

func listEvents(_ args: JSONObject) throws -> JSONObject {
    try requireCalendar()
    let calendars = try namedCalendars(args)
    let start = try parseDate(args["start"], "start")
    let end = try parseDate(args["end"], "end")
    let predicate = Shared.store.predicateForEvents(withStart: start, end: end, calendars: calendars)
    let events = Shared.store.events(matching: predicate)
        .sorted { ($0.startDate ?? .distantPast) < ($1.startDate ?? .distantPast) }
    return ["events": events.map(eventJSON)]
}

// One event by its identifier; a recurring event's occurrence also by its
// occurrence date, since every occurrence shares the identifier.
func findEvent(_ args: JSONObject) throws -> EKEvent {
    guard let id = string(args, "id"), !id.isEmpty else {
        throw HelperError(code: "bad-request", message: "an event id is missing")
    }
    guard let first = Shared.store.event(withIdentifier: id) else {
        throw HelperError(code: "not-found", message: "no event has that id")
    }
    guard let occurrenceText = string(args, "occurrence"), !occurrenceText.isEmpty else {
        return first
    }
    let occurrence = try parseDate(occurrenceText, "occurrence")
    let predicate = Shared.store.predicateForEvents(withStart: occurrence.addingTimeInterval(-86400),
                                             end: occurrence.addingTimeInterval(86400),
                                             calendars: [first.calendar])
    for e in Shared.store.events(matching: predicate) where e.eventIdentifier == id {
        if let o = e.occurrenceDate, abs(o.timeIntervalSince(occurrence)) < 1 {
            return e
        }
    }
    throw HelperError(code: "not-found", message: "no occurrence of that event at that time")
}

// MARK: - Contacts

func findContacts(_ args: JSONObject) throws -> JSONObject {
    let state = contactsStatus()
    guard state == "authorized" else {
        throw HelperError(code: state == "not-determined" ? "not-determined" : "permission-denied",
                          message: "contacts access is \(state)")
    }
    let predicate: NSPredicate
    if let email = string(args, "email"), !email.isEmpty {
        predicate = CNContact.predicateForContacts(matchingEmailAddress: email)
    } else if let name = string(args, "name"), !name.isEmpty {
        predicate = CNContact.predicateForContacts(matchingName: name)
    } else {
        throw HelperError(code: "bad-request", message: "find-contacts takes a name or an email")
    }
    let keys: [CNKeyDescriptor] = [
        CNContactGivenNameKey as CNKeyDescriptor,
        CNContactFamilyNameKey as CNKeyDescriptor,
        CNContactOrganizationNameKey as CNKeyDescriptor,
        CNContactEmailAddressesKey as CNKeyDescriptor,
    ]
    let found = try CNContactStore().unifiedContacts(matching: predicate, keysToFetch: keys)
    let top = (args["top"] as? Int) ?? 10
    let contacts = found.prefix(top).map { c -> JSONObject in
        [
            "name": [c.givenName, c.familyName].filter { !$0.isEmpty }.joined(separator: " "),
            "organization": c.organizationName,
            "emails": c.emailAddresses.map { $0.value as String },
        ]
    }
    return ["contacts": Array(contacts)]
}

// MARK: - Mail, through mail.js

// The script is `mailScriptSource`, which build-app.sh generates from
// mail.js, so nothing is loaded from beside the program. It goes to osascript
// as an argument and the request goes on stdin, as data.
func runMail(verb: String, args: JSONObject) throws -> JSONObject {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
    process.arguments = ["-l", "JavaScript", "-e", mailScriptSource]
    let input = Pipe(), output = Pipe(), errors = Pipe()
    process.standardInput = input
    process.standardOutput = output
    process.standardError = errors
    try process.run()
    let request = try JSONSerialization.data(withJSONObject: ["verb": verb, "args": args])
    try? input.fileHandleForWriting.write(contentsOf: request)
    try? input.fileHandleForWriting.close()
    // A search of a large mailbox takes longer than a read.
    let seconds: Double = ["search-messages", "find-thread"].contains(verb) ? 170 : 90
    let timer = DispatchWorkItem { if process.isRunning { process.terminate() } }
    DispatchQueue.global().asyncAfter(deadline: .now() + seconds, execute: timer)
    let data = output.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    timer.cancel()
    guard let answer = (try? JSONSerialization.jsonObject(with: data)) as? JSONObject else {
        let tail = String(decoding: errors.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        throw HelperError(code: process.terminationReason == .uncaughtSignal ? "timeout" : "internal",
                          message: "mail.js gave no answer: \(tail.suffix(300))")
    }
    if answer["ok"] as? Bool == true, let result = answer["result"] as? JSONObject {
        return result
    }
    let error = answer["error"] as? JSONObject ?? [:]
    throw HelperError(code: error["code"] as? String ?? "internal",
                      message: error["message"] as? String ?? "mail.js failed")
}

// MARK: - Status and first run

func status() -> JSONObject {
    let mail = mailStatus(ask: false)
    return [
        "version": helperVersion,
        "protocol": protocolVersion,
        "permissions": [
            "calendar": calendarStatus(),
            "contacts": contactsStatus(),
            "mail": mail,
        ],
        "mail_running": mail != "mail-not-running",
    ]
}

let prompts = Prompts()

/// The prompts for what is not decided yet, one after the other. `waiting`
/// in the answer: one is still on the screen, so ask again.
func requestAccess(_ args: JSONObject) -> JSONObject {
    let until = DispatchTime.now() + prompts.wait
    var waiting = false
    if args["calendar"] as? Bool == true && calendarStatus() == "not-determined" {
        waiting = !prompts.answered("calendar", until: until) { done in
            Shared.store.requestFullAccessToEvents { _, _ in done() }
        }
    }
    if !waiting && args["contacts"] as? Bool == true && contactsStatus() == "not-determined" {
        waiting = !prompts.answered("contacts", until: until) { done in
            CNContactStore().requestAccess(for: .contacts) { _, _ in done() }
        }
    }
    if !waiting && args["mail"] as? Bool == true {
        // This call itself waits for the person, so it has its own thread.
        waiting = !prompts.answered("mail", until: until) { done in
            Thread.detachNewThread {
                _ = mailStatus(ask: true)
                done()
            }
        }
    }
    var answer = status()
    answer["waiting"] = waiting
    return answer
}

// MARK: - Dispatch

// What this version serves: the `read` and `setup` classes of HELPER_VERBS
// in preprocessor/native_accounts.py.
let appVerbs: Set<String> = [
    "status", "request-access", "list-calendars", "list-events", "get-event", "find-contacts",
]
let mailVerbs: Set<String> = [
    "mail-status", "list-mailboxes", "list-messages", "search-messages", "get-message", "find-thread",
]

// The protocol's other verbs. Each changes a mailbox or a calendar, or sends.
let refusedVerbs: Set<String> = [
    "save-draft", "delete-draft", "move-message", "set-flags", "send-message",
    "create-event", "update-event", "delete-event",
]

func handle(_ request: JSONObject) -> JSONObject {
    var response: JSONObject = ["v": protocolVersion, "id": request["id"] as? String ?? ""]
    do {
        guard let verb = request["verb"] as? String else {
            throw HelperError(code: "bad-request", message: "the request names no verb")
        }
        guard !refusedVerbs.contains(verb) else {
            throw HelperError(code: "permission-denied", message: "this version of the helper only reads")
        }
        guard appVerbs.contains(verb) || mailVerbs.contains(verb) else {
            throw HelperError(code: "unknown-verb", message: "unknown verb \(verb.prefix(40))")
        }
        guard request["v"] as? Int == protocolVersion else {
            throw HelperError(code: "protocol", message: "protocol version mismatch")
        }
        let args = request["args"] as? JSONObject ?? [:]
        let result: JSONObject
        switch verb {
        case "status": result = status()
        case "request-access": result = requestAccess(args)
        case "list-calendars": result = try listCalendars()
        case "list-events": result = try listEvents(args)
        case "get-event":
            try requireCalendar()
            result = ["event": eventJSON(try findEvent(args))]
        case "find-contacts": result = try findContacts(args)
        default: result = try runMail(verb: verb, args: args)
        }
        response["ok"] = true
        response["result"] = result
    } catch let error as HelperError {
        response["ok"] = false
        response["error"] = ["code": error.code, "message": error.message]
    } catch {
        response["ok"] = false
        response["error"] = ["code": "internal", "message": String(describing: error)]
    }
    return response
}

func encoded(_ response: JSONObject) -> Data {
    return (try? JSONSerialization.data(withJSONObject: response, options: [.sortedKeys]))
        ?? Data("{\"ok\":false}".utf8)
}

func refusal(id: String, code: String, message: String) -> Data {
    return encoded(["v": protocolVersion, "id": id, "ok": false,
                    "error": ["code": code, "message": message]])
}

func answer(_ data: Data) -> Data {
    if data.count > maxRequestBytes {
        return refusal(id: "", code: "bad-request", message: "the request is too large")
    }
    guard let request = (try? JSONSerialization.jsonObject(with: data)) as? JSONObject else {
        return refusal(id: "", code: "bad-request", message: "the request is not a JSON object")
    }
    return encoded(handle(request))
}

// MARK: - Main

/// Runs a start that must confine itself first; a failure is one line and
/// exit 78, and nothing is served.
func start(_ body: () throws -> Int32) -> Never {
    do {
        exit(try body())
    } catch {
        say("not started: \((error as? StartError)?.message ?? String(describing: error))")
        exit(78)
    }
}

func usage() -> Never {
    FileHandle.standardError.write(Data("usage: Tacitus call | serve --queue DIR | version\n".utf8))
    exit(64)
}

// A child that exits before reading its input must not end this process.
signal(SIGPIPE, SIG_IGN)
umask(0o077)
let arguments = CommandLine.arguments
switch arguments.count > 1 ? arguments[1] : "" {
case "call":
    start {
        try confine(home: ownerHome(), writable: [])
        let data = try FileHandle.standardInput.read(upToCount: maxRequestBytes + 1) ?? Data()
        FileHandle.standardOutput.write(answer(data))
        return 0
    }
case "serve":
    guard arguments.count == 4, arguments[2] == "--queue" else { usage() }
    start { try serve(queue: arguments[3]) }
case "version":
    print("{\"version\": \"\(helperVersion)\", \"protocol\": \(protocolVersion)}")
    exit(0)
default:
    usage()
}
