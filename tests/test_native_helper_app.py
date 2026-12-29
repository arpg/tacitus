"""The files of Tacitus.app, the macOS helper, read on any OS
(deploy/macos/tacitus-native/app/).

It only reads: each verb of the protocol that changes something is refused
in the Swift, in mail.js and in the fake, and none of the code that would do
it is there. Its sandbox profile hides the same credential stores as the
mail mediator's. The bundle, the entitlements, the build script and the
launch agent have the shape the design gives them. The app built and run is
in tests/test_native_helper_live.py."""
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "scripts"))
import native_accounts as na  # noqa: E402

HELPER_DIR = ROOT / "deploy" / "macos" / "tacitus-native"
APP = HELPER_DIR / "app"
LABEL = "org.ea-system.tacitus-native"
REFUSED = {v for v, kind in na.HELPER_VERBS.items() if kind not in na.SERVED_CLASSES}
SERVED = set(na.HELPER_VERBS) - REFUSED


def _swift(name="main.swift"):
    return (APP / name).read_text()


def _all_swift():
    return "\n".join(_swift(p.name) for p in sorted(APP.glob("*.swift")))


def _verb_set(src, name):
    return set(re.findall(r'"([a-z-]+)"', src.split(f"let {name}: Set<String> = [", 1)[1].split("]", 1)[0]))


# ── only reads ───────────────────────────────────────────────────────

def test_the_app_serves_the_reads_and_refuses_every_other_verb():
    src = _swift()
    assert REFUSED == {"save-draft", "delete-draft", "move-message", "set-flags", "send-message",
                       "create-event", "update-event", "delete-event"}
    assert _verb_set(src, "refusedVerbs") == REFUSED
    assert _verb_set(src, "mailVerbs") == SERVED & na.MAIL_HELPER_VERBS
    assert _verb_set(src, "appVerbs") == SERVED - na.MAIL_HELPER_VERBS
    for verb in SERVED - na.MAIL_HELPER_VERBS:
        assert f'case "{verb}"' in src, verb
    for verb in REFUSED:
        assert f'case "{verb}"' not in src, verb


def test_a_refusal_comes_before_any_argument_is_read():
    body = _swift().split("func handle(", 1)[1].split("\nfunc ", 1)[0]
    refuse, unknown = body.index("refusedVerbs.contains"), body.index('"unknown-verb"')
    assert refuse < unknown < body.index('request["args"]')
    assert '"permission-denied"' in body[refuse:unknown]


def test_no_code_in_the_app_writes_to_a_calendar_or_to_mail():
    swift = _all_swift()
    for call in (r"\.save\(", r"\.remove\(", r"EKEvent\(", r"EKParticipant\(", r"CNSaveRequest",
                 r"\.commit\(", r"\.saveCalendar"):
        assert not re.search(call, swift), call
    js = (APP / "mail.js").read_text()
    for call in (r"\.save\(", r"\.send\(", r"Mail\.(delete|move|reply|forward|make)\(", r"OutgoingMessage",
                 r"\.push\(Mail", r"readStatus =", r"flaggedStatus =", r"\.close\("):
        assert not re.search(call, js), call


def test_the_mail_script_serves_the_mail_reads_and_refuses_the_rest():
    src = (APP / "mail.js").read_text()
    served = src.split("const VERBS = {", 1)[1].split("};", 1)[0]
    assert set(re.findall(r"^  '([a-z-]+)': ", served, re.M)) == SERVED & na.MAIL_HELPER_VERBS
    refused = src.split("const REFUSED = [", 1)[1].split("]", 1)[0]
    assert set(re.findall(r"'([a-z-]+)'", refused)) == REFUSED & na.MAIL_HELPER_VERBS
    assert "fileHandleWithStandardInput" in src and "function run(argv)" in src
    for forbidden in ("doShellScript", "eval(", "Function(", "runScript"):
        assert forbidden not in src, forbidden


# mail.js itself under node, with stand-ins for the macOS objects. `ask(verb,
# args, more)` runs one request; `Mail` is what Application('Mail') gives.
_JS = """
const vm = require('vm');
let asked = '';
const Mail = {running: () => false};
const c = vm.createContext({
  ObjC: {import: () => 0}, Application: () => Mail,
  $: {NSFileHandle: {fileHandleWithStandardInput: {readDataToEndOfFile: 0}}, NSUTF8StringEncoding: 4,
      NSString: {alloc: {initWithDataEncoding: () => ({js: asked})}}},
});
vm.runInContext(require('fs').readFileSync(%s, 'utf8'), c);
function ask(verb, args, more) {
  asked = JSON.stringify({verb: verb, args: args, ...more});
  return JSON.parse(vm.runInContext('run([])', c));
}
const out = {};
""" % json.dumps(str(APP / "mail.js"))

# One Mail account "Work" with the mailboxes a test puts in `boxes`, each a
# list of messages. `events` names every property read, `broken` the ones that
# fail: {'<mailbox>.<property>': <Apple event error number>}, a list property
# as '<mailbox>.*<property>', the messages that a test on the mailbox finds as
# '<mailbox>.*', the message with the id 1 as '#1', one property of it as
# '#1.<property>'. `shorter` drops the last item from that many reads of a list
# of dates.
_MAILBOXES = """
const boxes = {}, broken = {}, events = [];
let shorter = 0;
Mail.running = () => true;
function read(box, name, value, one) {
  events.push(name);
  const error = broken[one] || broken[one + '.' + name] || broken[box + '.' + name];
  if (error !== undefined) throw Object.assign(new Error('Mail got an error'), {errorNumber: error});
  return value;
}
const usual = {id: 0, messageId: null, subject: 'Lunch', sender: 'Sam <sam@example.org>', content: 'Text.',
               toRecipients: [], ccRecipients: [], bccRecipients: [], mailAttachments: [], allHeaders: '',
               dateReceived: null, dateSent: '2026-10-20T10:00:00Z', readStatus: false, flaggedStatus: false};
function message(box, given) {
  const out = {};
  Object.keys(given).forEach(name => { out[name] = () => read(box, name, given[name], '#' + given.id); });
  return out;
}
function matches(m, test) {
  if (test._and) return test._and.every(t => matches(m, t));
  if (test._or) return test._or.some(t => matches(m, t));
  const [name, want] = Object.entries(test)[0];
  if (want._greaterThan) return new Date(m[name]) > want._greaterThan;
  if (want._contains) return String(m[name] || '').includes(want._contains);
  return m[name] === want;
}
function collection(box, given) {
  const rows = given.map(m => ({...usual, ...m}));
  const all = () => read(box, '*', rows.map(m => message(box, m)));
  ['id', 'messageId', 'dateReceived', 'readStatus', 'flaggedStatus'].forEach(name => {
    all[name] = () => {
      const values = read(box, '*' + name, rows.map(m => m[name]));
      return name === 'dateReceived' && shorter-- > 0 ? values.slice(1) : values;
    };
  });
  all.whose = test => collection(box, rows.filter(m => matches(m, test)));
  all.byId = id => message(box, rows.find(m => m.id === id));
  return all;
}
const nested = name => ({name: () => name, mailboxes: () => read(name, 'mailboxes', [])});
const work = {name: () => 'Work', mailboxes: () => read('Work', 'mailboxes', Object.keys(boxes).map(nested))};
work.mailboxes.byName = name => ({
  name: () => read(name, 'name', boxes[name] ? name : missing()), messages: collection(name, boxes[name] || [])});
function missing() { throw Object.assign(new Error("Can't get object."), {errorNumber: -1728}); }
Mail.accounts = {whose: test => () => (test.name === 'Work' ? [work] : [])};
const named = (...names) => names.map(n => ({account: 'Work', mailbox: n}));
const inbox = more => ({account: 'Work', mailbox: 'Inbox', ...more});
"""


def _node(script):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    r = subprocess.run(["node", "-e", script + "\nconsole.log(JSON.stringify(out));"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _error(answer):
    assert answer["ok"] is False and "result" not in answer, answer
    return answer["error"]["code"]


def test_the_mail_script_answers_a_refused_and_an_unknown_verb():
    out = _node(_JS + """
for (const verb of %s) out[verb] = ask(verb);
// Mail started after the helper found it not running: nothing is read.
Mail.running = () => true;
for (const verb of ['mail-status', 'list-messages']) out['started ' + verb] = ask(verb, {}, {mail_running: false});
""" % json.dumps(sorted(REFUSED & na.MAIL_HELPER_VERBS) + ["toString", "mail-status", "list-messages"]))
    for verb in REFUSED & na.MAIL_HELPER_VERBS:
        assert out[verb]["error"]["code"] == "permission-denied", verb
    assert out["toString"]["error"]["code"] == "unknown-verb"
    assert out["mail-status"] == {"ok": True, "result": {"running": False, "accounts": []}}
    assert out["list-messages"]["error"]["code"] == "mail-not-running"
    assert out["started mail-status"] == out["mail-status"]
    assert out["started list-messages"]["error"]["code"] == "mail-not-running"


def test_a_mailbox_that_mail_did_not_read_is_an_error_and_never_an_empty_list():
    out = _node(_JS + _MAILBOXES + """
boxes.Inbox = [{id: 1, messageId: 'one@example.org', dateReceived: '2026-10-20T10:00:00Z'}];
boxes.Empty = [];
const reads = {
  full: () => ask('list-messages', inbox({detail: 'full'})),
  ids: () => ask('list-messages', inbox({detail: 'ids'})),
  search: () => ask('search-messages', {mailboxes: named('Empty', 'Inbox'), query: 'Lunch'}),
};
for (const [name, run] of Object.entries(reads)) {
  out[name] = run();
  for (const list of ['*id', '*dateReceived']) {
    for (const [why, number] of [['other', -10000], ['timeout', -1712], ['refused', -1743]]) {
      broken['Inbox.' + list] = number;
      out[name + ' ' + why + ' ' + list] = run();
    }
    delete broken['Inbox.' + list];
  }
  // Mail that reads nothing at all: every list fails in the same way.
  const lists = ['*id', '*messageId', '*dateReceived', '*readStatus', '*flaggedStatus'].map(list => 'Inbox.' + list);
  lists.forEach(list => { broken[list] = -10000; });
  out[name + ' nothing'] = run();
  lists.forEach(list => { delete broken[list]; });
}
out.empty = ask('list-messages', {account: 'Work', mailbox: 'Empty', detail: 'full'});
out.unmatched = ask('search-messages', {mailboxes: named('Inbox'), query: 'Dinner'});
out.unknown = ask('list-messages', {account: 'Work', mailbox: 'Nowhere'});
broken['Inbox.name'] = -1712;
out['slow name'] = reads.full();
""")
    for name in ("full", "ids", "search"):
        assert [m["message_id"] for m in out[name]["result"]["messages"]] == ["one@example.org"], name
        for column in ("*id", "*dateReceived"):
            assert _error(out[f"{name} other {column}"]) == "internal"
            assert _error(out[f"{name} timeout {column}"]) == "timeout"
            assert _error(out[f"{name} refused {column}"]) == "permission-denied"
        assert _error(out[f"{name} nothing"]) == "internal"
    assert out["empty"] == out["unmatched"] == {"ok": True, "result": {"messages": [], "has_more": False}}
    assert _error(out["unknown"]) == "not-found" and _error(out["slow name"]) == "timeout"


def test_a_lookup_that_mail_did_not_do_is_an_error_and_never_no_message():
    out = _node(_JS + _MAILBOXES + """
boxes.Inbox = [{id: 1, messageId: 'one@example.org', dateReceived: '2026-10-20T10:00:00Z'}];
boxes.Empty = [];
const reads = {
  message: list => ask('get-message', {mailboxes: list, message_id: 'one@example.org'}),
  thread: list => ask('find-thread', {mailboxes: list, root: 'one@example.org'}),
  search: list => ask('search-messages', {mailboxes: list, query: 'Lunch'}),
};
for (const [name, run] of Object.entries(reads)) {
  out[name + ' no mailbox'] = run([]);
  for (const number of [-10000, -1712]) {
    broken['Empty.*'] = broken['Empty.*id'] = number;
    out[name + number] = run(named('Inbox', 'Empty'));
  }
}
out.boxes = ask('list-mailboxes', {account: 'Work'});
broken['Inbox.mailboxes'] = -10000;       // a mailbox with none below it
out['no nested'] = ask('list-mailboxes', {account: 'Work'});
broken['Work.mailboxes'] = -10000;
out['boxes unread'] = ask('list-mailboxes', {account: 'Work'});
""")
    for name in ("message", "thread", "search"):
        assert _error(out[name + "-10000"]) == "internal" and _error(out[name + "-1712"]) == "timeout", name
        assert _error(out[name + " no mailbox"]) == "bad-request", name
    assert out["boxes"] == out["no nested"] == {"ok": True, "result": {"mailboxes": ["Empty", "Inbox"]}}
    assert _error(out["boxes unread"]) == "internal"


def test_a_message_that_mail_does_not_answer_for_is_not_given_with_blanks():
    """A blank in what says who wrote a message, when and in which thread
    would take it out of its thread. A message that has left is skipped."""
    out = _node(_JS + _MAILBOXES + """
const reply = {allHeaders: 'References: <root@example.org>\\r\\n', dateReceived: '2026-10-20T10:00:00Z'};
boxes.Inbox = [{...reply, id: 1, messageId: 'one@example.org'}, {...reply, id: 2, messageId: 'two@example.org'}];
const reads = {
  list: () => ask('list-messages', inbox()),
  search: () => ask('search-messages', {mailboxes: named('Inbox'), query: 'Lunch'}),
  thread: () => ask('find-thread', {mailboxes: named('Inbox'), root: 'root@example.org'}),
  message: () => ask('get-message', {mailboxes: named('Inbox'), message_id: 'one@example.org'}),
};
for (const [name, run] of Object.entries(reads)) {
  out[name] = run();
  for (const what of ['messageId', 'allHeaders', 'dateReceived', 'dateSent', 'sender', 'subject', 'toRecipients']) {
    for (const number of [-10000, -600, -1712]) {
      broken['Inbox.' + what] = number;
      out[[name, what, number]] = run();
    }
    delete broken['Inbox.' + what];
  }
  broken['#1.allHeaders'] = -1728;        // the message is still there
  out[name + ' no headers'] = run();
  delete broken['#1.allHeaders'];
  broken['Inbox.mailAttachments'] = broken['Inbox.flaggedStatus'] = -10000;
  out[name + ' details'] = run();
  delete broken['Inbox.mailAttachments'];
  delete broken['Inbox.flaggedStatus'];
  broken['#1'] = -1728;
  out[name + ' one left'] = run();
  broken['#2'] = -1728;
  out[name + ' none left'] = run();
  delete broken['#1'];
  delete broken['#2'];
}
""")
    for name in ("list", "search", "thread", "message"):
        for what in ("messageId", "allHeaders", "dateReceived", "dateSent", "sender", "subject", "toRecipients"):
            for number, code in ((-10000, "internal"), (-600, "internal"), (-1712, "timeout")):
                assert _error(out[f"{name},{what},{number}"]) == code, (name, what, number)
        assert _error(out[name + " no headers"]) == _error(out[name + " none left"]) == "internal", name
        assert out[name + " details"] == out[name], name
    for name in ("list", "search", "thread"):
        assert [m["message_id"] for m in out[name]["result"]["messages"]] == ["one@example.org", "two@example.org"]
        assert out[name]["result"]["messages"][0]["headers"]["references"] == "<root@example.org>"
        assert [m["message_id"] for m in out[name + " one left"]["result"]["messages"]] == ["two@example.org"]
    assert _error(out["message one left"]) == "internal"        # found, so it is not absent


def test_lists_of_different_lengths_are_read_once_more():
    out = _node(_JS + _MAILBOXES + """
boxes.Inbox = [{id: 1, messageId: 'one@example.org', dateReceived: '2026-10-20T10:00:00Z'},
               {id: 2, messageId: 'two@example.org', dateReceived: '2026-10-21T10:00:00Z'}];
for (const detail of ['full', 'ids']) {
  for (const times of [1, 2]) {
    shorter = times;
    out[detail + times] = ask('list-messages', inbox({detail: detail}));
  }
}
""")
    for detail in ("full", "ids"):
        assert [m["message_id"] for m in out[detail + "1"]["result"]["messages"]] == [
            "two@example.org", "one@example.org"]
        assert _error(out[detail + "2"]) == "internal"


def test_a_list_of_ids_reads_no_message_one_by_one():
    out = _node(_JS + _MAILBOXES + """
boxes.Inbox = [{id: 1, messageId: '<one@example.org>', dateReceived: '2026-10-20T10:00:00Z', flaggedStatus: true},
               {id: 2, messageId: null, dateReceived: '2026-10-21T10:00:00Z', readStatus: true},
               {id: 3, messageId: 'three@example.org', dateReceived: '2026-10-19T10:00:00Z'}];
out.two = ask('list-messages', inbox({detail: 'ids', top: 2}));
out.since = ask('list-messages', inbox({detail: 'ids', since: '2026-10-20T10:00:00Z'}));
out.events = [...new Set(events)].sort();
out.full = ask('list-messages', inbox({detail: 'full'}));
out.none = ask('list-messages', inbox());
for (const detail of ['bodies', '', null, 'toString']) out['detail ' + detail] = ask('list-messages', inbox({detail: detail}));
""")
    assert out["events"] == ["*dateReceived", "*flaggedStatus", "*id", "*messageId", "*readStatus", "name"]
    assert out["two"]["result"] == {"has_more": True, "messages": [
        {"account": "Work", "mailbox": "Inbox", "local_id": 2, "message_id": "",
         "date_received": "2026-10-21T10:00:00.000Z", "read": True, "flagged": False},
        {"account": "Work", "mailbox": "Inbox", "local_id": 1, "message_id": "one@example.org",
         "date_received": "2026-10-20T10:00:00.000Z", "read": False, "flagged": True}]}
    assert [m["local_id"] for m in out["since"]["result"]["messages"]] == [2]      # later, not equal
    assert out["none"] == out["full"] and out["full"]["result"]["messages"][0]["subject"] == "Lunch"
    for detail in ("bodies", "", "null", "toString"):
        assert _error(out["detail " + detail]) == "bad-request", detail


def test_two_different_messages_with_one_message_id_are_ambiguous():
    out = _node(_JS + _MAILBOXES + """
const one = {id: 1, messageId: 'one@example.org', dateReceived: '2026-10-20T10:00:00Z'};
boxes.Inbox = [one];
boxes['All Mail'] = [{...one, id: 7, dateReceived: '2026-10-20T10:00:05Z'}];
boxes.Other = [];
const get = (...names) => ask('get-message', {mailboxes: named(...names), message_id: '<one@example.org>'});
out.copies = get('All Mail', 'Inbox');
for (const change of [{sender: 'Lee <lee@example.net>'}, {subject: 'Dinner'}, {dateSent: '2026-10-19T10:00:00Z'}]) {
  boxes.Other = [{...one, ...change}];
  out[Object.keys(change)[0]] = get('Inbox', 'Other');
}
boxes.Twice = [one, {...one, id: 2, subject: 'Dinner'}];
out.twice = get('Twice');
broken['Other.sender'] = -10000;
out.unread = get('Inbox', 'Other');
boxes.Other = [];
out.absent = get('Other');
out['no mailbox'] = get('Inbox', 'Nowhere');
out['no id'] = ask('get-message', {mailboxes: named('Inbox'), message_id: '<>'});
""")
    assert out["copies"]["result"]["message"]["mailbox"] == "All Mail"       # the first in the given order
    assert "ambiguous" not in out["copies"]["result"]
    for name in ("sender", "subject", "dateSent", "twice"):
        assert out[name]["result"]["ambiguous"] is True, name
    assert _error(out["unread"]) == "internal"
    assert out["absent"] == {"ok": True, "result": {"message": None}}
    assert _error(out["no mailbox"]) == "not-found" and _error(out["no id"]) == "bad-request"


def test_every_error_code_is_one_of_the_protocols():
    swift, js = _all_swift(), (APP / "mail.js").read_text()
    codes = set(re.findall(r'code: "([a-z-]+)"', swift))
    codes |= set(re.findall(r"fail\('([a-z-]+)'", js)) | set(re.findall(r"code: '([a-z-]+)'", js))
    assert codes and codes <= na.ERROR_CODES, codes - na.ERROR_CODES
    assert f"let protocolVersion = {na.PROTOCOL_VERSION}" in swift


# ── confined ─────────────────────────────────────────────────────────

def _hidden():
    r = subprocess.run(["bash", "-c", f'. "{ROOT}/deploy/macos/mediator-sandbox.sh"; printf %s "$HIDDEN"'],
                       capture_output=True, text=True, check=True)
    return r.stdout.splitlines()


def test_the_profile_hides_the_credential_stores_the_mediators_hides():
    listed = _swift("Sandbox.swift").split("let hiddenPaths = [", 1)[1].split("\n]", 1)[0]
    ours = re.findall(r'^    "([^"]+)",$', listed, re.M)
    assert ours == _hidden() and len(ours) > 20
    # The two forms the Swift knows; the shell file's third is a prefix.
    assert not [name for name in ours if name.endswith("*")]


def test_the_profile_denies_what_a_reader_does_not_need():
    profile = _swift("Sandbox.swift").split("func helperProfile(", 1)[1].split('return """', 1)[1].split('"""', 1)[0]
    rules = " ".join(profile.split())
    for rule in ('(deny network*)', '(deny file-write* (subpath "/"))', '(deny appleevent-send)',
                 '(allow appleevent-send (appleevent-destination "com.apple.mail"))', '(deny process-exec)',
                 '(allow process-exec (literal "/usr/bin/osascript"))', '(deny lsopen)', '(deny job-creation)',
                 '(deny user-preference-write)'):
        assert rule in rules, rule
    # A later rule wins, so each denial stands after the grant it narrows and
    # each grant after the denial it opens.
    order = [rules.index(x) for x in ("(allow default)", "(deny file-write*", "(allow file-write*",
                                      "(deny file-read* file-write*")]
    assert order == sorted(order)
    assert rules.count("(allow ") == 4  # default, the two folders, Mail, osascript
    for name in ("nsurlsessiond", "SecurityServer", "securityd.xpc", "security.agent", "security.authhost"):
        assert f'(global-name "com.apple.{name}")' in rules, name


def test_the_helper_mounts_nothing_as_the_mediator_does():
    """The mount operations and the services that mount, the same as in the
    mediator's profile."""
    mounts = (r"\(deny file-mount [^)]*\)", r'\(global-name-prefix "[^"]+"\)')
    ours, theirs = ([re.findall(rule, text) for rule in mounts] for text in (
        _swift("Sandbox.swift"), (ROOT / "deploy" / "macos" / "mediator-sandbox.sh").read_text()))
    assert ours == theirs and len(ours[0]) == 1 and len(ours[1]) == 6


def test_the_app_confines_itself_before_it_serves():
    serve = _swift("Queue.swift").split("func serve(queue: String)", 1)[1]
    steps = [serve.index(x) for x in ("ownerHome()", "privateFolder(queue)", "privateFolder(\"\\(home)/",
                                      "try confine(", "try writeRunning(", "serveRequests(")]
    assert steps == sorted(steps)
    call = _swift().split('case "call":', 1)[1]
    assert call.index("confine(") < call.index("standardInput")
    assert "exit(78)" in _swift()
    # No store of calendars exists before the profile: main.swift runs its
    # top-level lines at start.
    assert not re.search(r"^let \w+ = (EK|CN)\w+\(", _swift(), re.M)
    assert "ProcessInfo" not in _all_swift() and "getenv" not in _all_swift()


def test_no_prompt_holds_the_agent_past_a_requests_deadline():
    swift = _all_swift()
    assert not re.search(r"\.wait\(\)", swift)    # each wait for a person has an end
    wait = int(re.search(r"^    prompts\.wait = (\d+)$", _swift("Queue.swift"), re.M).group(1))
    assert 2 * wait <= na.DEFAULT_TIMEOUT_S


# ── Mail's own thread ────────────────────────────────────────────────

def _number(name):
    return float(re.search(rf"^let {name}: Double = ([0-9.]+)$", _swift("Mail.swift"), re.M).group(1))


def test_the_helper_and_the_sender_agree_on_the_limits():
    """No sender gives up on an answer that still comes: the helper's numbers
    for a request that names no wait are the sender's, a script ends before
    its sender does, and so does what the sender itself runs in."""
    assert _number("appWait") == na.DEFAULT_TIMEOUT_S and _number("mailWait") == na.MAIL_TIMEOUT_S
    margin, limits = _number("answerMargin"), {_number("mailLimit"), _number("mailSearchLimit")}
    assert margin > 0 and max(limits) + margin <= na.MAIL_TIMEOUT_S <= _number("longestWait")
    import mail_mediator
    assert na.MAIL_TIMEOUT_S < mail_mediator.EXEC_TIMEOUT_S
    assert margin < na.LEAST_WAIT_S      # the helper runs each request that a command still places
    import native_app
    assert max(limits) + margin < native_app.OLD_WAIT_S
    said = re.search(r"a search in Mail takes up to (\d+) seconds", (ROOT / "scripts" / "native_app.py").read_text())
    assert float(said.group(1)) == max(limits)
    fake = na.FakeNativeHelper
    assert (fake.LIMIT_S, fake.SEARCH_LIMIT_S, fake.MARGIN_S) == (
        _number("mailLimit"), _number("mailSearchLimit"), margin)
    searches = _swift("Mail.swift").split("let mailSearches: Set<String> = [", 1)[1].split("]", 1)[0]
    assert set(re.findall(r'"([a-z-]+)"', searches)) == fake.SEARCHES == {"search-messages", "find-thread"}


def test_only_request_access_puts_up_the_prompt_for_mail():
    """An Apple event to a Mail that may not be read yet puts up the prompt,
    so the look at the permission comes before the script."""
    asks = {p.name: re.findall(r"mailStatus\(ask: (true|false)\)", p.read_text()) for p in APP.glob("*.swift")}
    assert asks["Mail.swift"] == ["false"] and asks["main.swift"].count("true") == 1
    body = _swift().split("func requestAccess(", 1)[1].split("\n}", 1)[0]
    assert "mailStatus(ask: true)" in body
    run = _swift("Mail.swift").split("func runMail(", 1)[1]
    assert run.index("try requireMail()") < run.index("try mailWorker.start(process)")
    require = _swift("Mail.swift").split("func requireMail()", 1)[1].split("\n}", 1)[0]
    assert 'case "not-determined": throw HelperError(code: "not-determined"' in require


def test_a_mail_script_starts_only_for_the_worker():
    """One start of the script, in the lock that a stop of the helper takes."""
    swift = _all_swift()
    assert swift.count("process.run()") == 1 and swift.count("Process()") == 1
    assert "process.run()" in _swift("Mail.swift").split("func start(_ process", 1)[1].split("\n    }", 1)[0]
    run = _swift("Mail.swift").split("func runMail(", 1)[1]
    # The limit runs before the write, which a script that does not read holds.
    assert run.index("asyncAfter(") < run.index("write(contentsOf: request)")


# ── the bundle ───────────────────────────────────────────────────────

def test_the_bundle_is_named_tacitus_and_says_why_it_asks():
    info = plistlib.loads((APP / "Info.plist").read_bytes())
    for key in ("CFBundleName", "CFBundleDisplayName", "CFBundleExecutable", "CFBundleIconFile"):
        assert info[key] == "Tacitus", key
    assert info["CFBundleIdentifier"] == LABEL and info["CFBundlePackageType"] == "APPL"
    assert info["LSUIElement"] is True and info["LSMinimumSystemVersion"] == "14.0"
    for key in ("NSCalendarsFullAccessUsageDescription", "NSContactsUsageDescription",
                "NSAppleEventsUsageDescription"):
        assert info[key].startswith("Tacitus "), key
    assert f'let helperVersion = "{info["CFBundleShortVersionString"]}"' in _swift()


def test_the_entitlements_are_the_three_the_app_needs():
    assert plistlib.loads((APP / "entitlements.plist").read_bytes()) == {
        "com.apple.security.automation.apple-events": True,
        "com.apple.security.personal-information.calendars": True,
        "com.apple.security.personal-information.addressbook": True,
    }


def test_the_icon_is_an_icns_file():
    head = (APP / "Tacitus.icns").read_bytes()
    assert head[:4] == b"icns" and int.from_bytes(head[4:8], "big") == len(head)


def test_the_build_script_builds_for_both_processors_and_installs_nothing():
    script = APP / "build-app.sh"
    src = script.read_text()
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    assert os.access(script, os.X_OK) and "set -euo pipefail" in src
    for part in ("for arch in arm64 x86_64", "-apple-macos14.0", "lipo -create", "--sign -", "--options runtime",
                 "--entitlements", "--verify --strict --all-architectures", "ditto -c -k --keepParent",
                 "shasum -a 256"):
        assert part in src, part
    assert "sudo " not in src and "launchctl" not in src
    # Every source of the app is one the script names, and the app loads no
    # script from beside itself.
    for path in APP.iterdir():
        assert path.name in src, path.name
    assert "mailScriptSource" in _swift("Mail.swift") and '"mail.js"' not in _all_swift()
    # What the script refuses to put in a Swift raw string.
    js = (APP / "mail.js").read_text()
    assert '"""' not in js and "\\#" not in js


def test_the_launch_agent_runs_the_app_in_the_owners_session():
    text = (HELPER_DIR / f"{LABEL}.plist.in").read_text()
    text = text.replace("@QUEUE@", "/Users/owner/.ea-private/native-queue").replace("@OWNER_HOME@", "/Users/owner")
    agent = plistlib.loads(text.encode())
    program = "/Users/owner/Applications/Tacitus.app/Contents/MacOS/Tacitus"
    assert agent["ProgramArguments"] == [program, "serve", "--queue", "/Users/owner/.ea-private/native-queue"]
    assert na.HELPER_BIN.parts[-5:] == Path(program).parts[-5:]
    assert na.QUEUE_DIR in agent["ProgramArguments"][-1]
    assert agent["Label"] == LABEL and agent["LimitLoadToSessionType"] == "Aqua"
    assert agent["KeepAlive"] is True and agent["RunAtLoad"] is True and agent["ThrottleInterval"] == 10
    folder = re.search(r'let helperFolderName = "([^"]+)"', _swift("Sandbox.swift")).group(1)
    assert agent["StandardErrorPath"] == f"/Users/owner/{folder}/helper.log"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
